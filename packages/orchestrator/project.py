"""Durable goals, worker requirements and questions for one project lead."""
import asyncio
import json
import os
import re
import uuid
from dataclasses import dataclass, field


PROJECT_MIGRATIONS = """
CREATE TABLE IF NOT EXISTS project_orchestration (
    thread_id TEXT PRIMARY KEY REFERENCES workspaces(id) ON DELETE CASCADE,
    state JSONB NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
"""


def _bounded_entries(entries, budget):
    selected = []
    for entry in reversed(entries):
        compact = {key: value[:1000] if isinstance(value, str) else value
                   for key, value in entry.items()}
        size = len(json.dumps(compact, ensure_ascii=False).encode("utf-8"))
        if size <= budget:
            selected.append(compact)
            budget -= size
    return list(reversed(selected))


@dataclass
class WorkerControl:
    revision: int = 1
    instruction: str = ""
    changed: asyncio.Event = field(default_factory=asyncio.Event)

    def update(self, instruction: str) -> None:
        self.instruction = instruction
        self.revision += 1
        self.changed.set()


class ProjectCoordinator:
    def __init__(self, thread_id, pool, submit, *, clean=lambda text: text, workspace_dir=""):
        self.workspace_dir = workspace_dir
        self.thread_id = thread_id
        self.pool = pool
        self.submit = submit
        self.clean = clean
        self.state = {"goals": {}, "tasks": {}, "questions": {}, "decisions": [], "events": {}}
        self.current_event = ""
        self.current_goal = ""
        self.loaded = False
        self.lock = asyncio.Lock()
        self.controls: dict[str, WorkerControl] = {}
        self.answers: dict[str, asyncio.Future] = {}
        self.manager = None

    async def load(self):
        if self.loaded:
            return
        interrupted = []
        async with self.lock:
            if self.loaded:
                return
            if self.pool is not None:
                async with self.pool.connection() as conn:
                    row = await (await conn.execute(
                        "SELECT state FROM project_orchestration WHERE thread_id = %s",
                        (self.thread_id,),
                    )).fetchone()
                if row:
                    self.state.update(row[0])
                    for task in self.state["tasks"].values():
                        if task["status"] in ("queued", "running", "waiting"):
                            task["status"] = "interrupted"
                            interrupted.append(task)
            self.current_goal = next((g["id"] for g in reversed(list(self.state["goals"].values()))
                                      if g["status"] == "active"), "")
            for question in self.state["questions"].values():
                if question["status"] == "waiting":
                    question["status"] = "interrupted"
            self.loaded = True
        for event in list(self.state["events"].values()):
            if event["status"] == "pending":
                if event["kind"] == "worker_question":
                    event["status"] = "handled"
                else:
                    await self.submit(event["goal_id"], event["kind"], {**event["payload"], "event_id": event["id"]})
        for task in interrupted:
            await self.emit_event(task["goal_id"], "worker_interrupted", task)

    async def save(self):
        if self.pool is None:
            return
        async with self.lock:
            async with self.pool.connection() as conn:
                await conn.execute(
                    "INSERT INTO project_orchestration (thread_id, state) VALUES (%s, %s::jsonb) "
                    "ON CONFLICT (thread_id) DO UPDATE SET state = EXCLUDED.state, updated_at = now()",
                    (self.thread_id, json.dumps(self.state, ensure_ascii=False)),
                )

    async def prepare_turn(self, prompt, client_id, internal):
        await self.load()
        if not internal:
            goal_id = client_id or uuid.uuid4().hex
            if not re.fullmatch(r"[a-zA-Z0-9_-]+", goal_id):
                goal_id = uuid.uuid5(uuid.NAMESPACE_URL, f"{self.thread_id}:{client_id}").hex
            self.state["goals"].setdefault(goal_id, {
                "id": goal_id, "request": self.clean(prompt), "criteria": "",
                "revision": 1, "status": "active", "steps": 0,
            })
            self.current_goal = goal_id
            await self.save()
        else:
            match = re.match(r"\[ANA GOAL ([a-zA-Z0-9_-]+)\]", prompt)
            if match and match[1] in self.state["goals"]:
                self.current_goal = match[1]
            else:
                goal_id = "recovery-" + uuid.uuid5(uuid.NAMESPACE_URL, f"{self.thread_id}:{client_id}:{prompt}").hex
                self.state["goals"].setdefault(goal_id, {
                    "id": goal_id, "request": self.clean(prompt), "criteria": "",
                    "revision": 1, "status": "active", "steps": 0, "recovered": True,
                })
                self.current_goal = goal_id
                await self.save()
        event = re.search(r"\[EVENT ([a-f0-9]+)\]", prompt) if internal else None
        self.current_event = event[1] if event else ""
        return self.context()

    async def emit_event(self, goal_id, kind, payload):
        event_id = uuid.uuid4().hex
        self.state["events"][event_id] = {
            "id": event_id, "goal_id": goal_id, "kind": kind,
            "payload": payload.copy(), "status": "pending",
        }
        await self.save()
        await self.submit(goal_id, kind, {**payload, "event_id": event_id})

    async def acknowledge(self):
        event = self.state["events"].get(self.current_event)
        if event is not None:
            event["status"] = "handled"
            await self.save()

    def context(self):
        tasks = [{key: value for key, value in task.items() if key != "output"}
                 for task in self.state["tasks"].values()]
        goals = [g for g in self.state["goals"].values() if g["id"] != self.current_goal]
        if self.current_goal in self.state["goals"]:
            goals.append(self.state["goals"][self.current_goal])
        questions = [q for q in self.state["questions"].values() if q["status"] == "waiting"]
        snapshot = {
            "current_goal": self.current_goal,
            "goals": _bounded_entries(goals, 6000),
            "tasks": _bounded_entries(tasks, 10000),
            "questions": _bounded_entries(questions, 4000),
            "decisions": _bounded_entries(self.state["decisions"], 4000),
            "task_count": len(tasks),
        }
        return "[PROJECT STATE]\n" + json.dumps(snapshot, ensure_ascii=False)

    async def add_task(self, task_id, title, prompt, goal_id, needs, priority):
        await self.load()
        goal = self.state["goals"].get(goal_id)
        if goal is None or goal["status"] != "active":
            raise ValueError("진행 중인 목표 ID가 필요합니다. project_state로 확인하세요.")
        try:
            limit = max(1, int(os.environ.get("ANA_MAX_GOAL_TASKS", "30")))
        except ValueError:
            limit = 30
        if goal["steps"] >= limit:
            raise ValueError(f"이 목표의 자동 위임 {limit}회에 도달했습니다. 진행 상황과 남은 작업을 보고하세요.")
        for need in needs:
            if need not in self.state["tasks"]:
                raise ValueError(f"알 수 없는 선행 작업: {need}")
        goal["steps"] += 1
        self.controls[task_id] = WorkerControl()
        self.state["tasks"][task_id] = {
            "id": task_id, "goal_id": goal_id, "title": title,
            "prompt": self.clean(prompt), "needs": needs, "priority": priority,
            "revision": 1, "status": "queued",
        }
        await self.save()

    async def finish_task(self, task_id, result):
        task = self.state["tasks"][task_id]
        if task["status"] == "cancelled":
            result = {**result, "status": "cancelled"}
        task.update({key: result[key] for key in (
            "status", "workspace_id", "workspace_path", "commit", "verification", "error"
        ) if key in result})
        if result.get("revision", task["revision"]) != task["revision"]:
            task["status"] = "superseded"
        task["output"] = self.clean(result.get("output", ""))[-4000:]
        await self.save()
        await self.emit_event(task["goal_id"], "worker_result", task)

    async def ask(self, agent_id, questions):
        task_id = agent_id.removeprefix("routed:")
        task = self.state["tasks"].get(task_id)
        if task is None or task["status"] not in ("running", "waiting"):
            raise ValueError("실행 중인 워커의 질문만 리드에게 전달할 수 있습니다.")
        question_id = uuid.uuid4().hex
        future = asyncio.get_running_loop().create_future()
        self.answers[question_id] = future
        question = {"id": question_id, "task_id": task_id, "goal_id": task["goal_id"],
                    "questions": json.loads(self.clean(json.dumps(questions, ensure_ascii=False))),
                    "revision": task["revision"], "status": "waiting"}
        self.state["questions"][question_id] = question
        task["status"] = "waiting"
        await self.save()
        try:
            await self.emit_event(task["goal_id"], "worker_question", question)
            answers = await asyncio.wait_for(future, timeout=900)
            return {"answered": True, "answers": answers}
        except asyncio.TimeoutError:
            question["status"] = "timeout"
            return {"answered": False, "answers": [], "note": "Lead answer timed out. Report the blocker; do not guess."}
        finally:
            self.answers.pop(question_id, None)
            if question["status"] == "waiting":
                question["status"] = "cancelled"
            if task["status"] == "waiting":
                task["status"] = "running"
            await self.save()

    async def action(self, action, **arguments):
        await self.load()
        if action == "state":
            if arguments.get("task_id"):
                task = self.state["tasks"].get(arguments["task_id"])
                if task is None:
                    raise ValueError("알 수 없는 작업입니다.")
                return {"status": "ok", "task": task}
            return {"status": "ok", "context": self.context()}
        if action == "answer":
            question = self.state["questions"].get(arguments.get("question_id"))
            if not question or question["status"] != "waiting":
                raise ValueError("대기 중인 질문이 없습니다.")
            task = self.state["tasks"][question["task_id"]]
            if question["revision"] != task["revision"]:
                raise ValueError("요구사항 변경 전 질문입니다. 최신 작업 상태를 확인하세요.")
            answers = arguments.get("answers", [])
            if len(answers) != len(question["questions"]):
                raise ValueError("질문마다 답변이 필요합니다.")
            future = self.answers.get(question["id"])
            if future is None or future.done():
                raise ValueError("질문한 워커가 더 이상 대기하지 않습니다.")
            question.update(status="answered", answers=answers)
            self.state["decisions"].append({
                "task_id": task["id"], "goal_id": task["goal_id"], "revision": task["revision"],
                "questions": question["questions"], "answers": answers,
            })
            await self.save()
            future.set_result(answers)
            return {"status": "ok", "context": self.context()}
        elif action == "goal":
            goal = self.state["goals"].get(arguments.get("goal_id") or self.current_goal)
            if goal is None:
                raise ValueError("알 수 없는 목표입니다.")
            status = arguments.get("status") or goal["status"]
            tasks = [t for t in self.state["tasks"].values() if t["goal_id"] == goal["id"]]
            if status == "done" and any(t["status"] not in ("integrated", "cancelled", "superseded") for t in tasks):
                raise ValueError("미통합 또는 진행 중인 작업이 있습니다.")
            if status not in ("active", "blocked", "done"):
                raise ValueError("지원하지 않는 목표 상태입니다.")
            if arguments.get("verify"):
                goal["verify"] = arguments["verify"]
            if status == "done" and goal.get("verify"):
                from packages.orchestrator.verification import verify
                checked = await verify(goal["verify"], self.workspace_dir)
                goal["verification"] = checked.as_dict()
                if not checked.ran or not checked.passed:
                    await self.save()
                    raise ValueError("목표 완료 검증에 실패했습니다.")
            if arguments.get("criteria"):
                goal["criteria"] = self.clean(arguments["criteria"])
                goal["revision"] += 1
            if arguments.get("amends_request") and self.current_goal != goal["id"]:
                source = self.state["goals"].get(self.current_goal)
                if source is None or any(t["goal_id"] == source["id"] for t in self.state["tasks"].values()):
                    raise ValueError("새 요청에 이미 배정된 작업이 있습니다. 해당 작업을 먼저 정리하세요.")
                source.update(status="linked", linked_to=goal["id"])
                self.current_goal = goal["id"]
            goal["status"] = status
            if status == "done":
                for linked in self.state["goals"].values():
                    if linked.get("linked_to") == goal["id"]:
                        linked["status"] = "done"
        elif action == "control":
            task_id = arguments.get("task_id")
            task = self.state["tasks"].get(task_id)
            if task is None:
                raise ValueError("알 수 없는 작업입니다.")
            operation = arguments.get("operation")
            if operation == "update":
                if task["status"] not in ("queued", "running", "waiting"):
                    raise ValueError("종료된 작업은 새 후속 작업으로 위임하세요.")
                instruction = self.clean(arguments.get("instruction", "")).strip()
                if not instruction:
                    raise ValueError("변경할 요구사항이 필요합니다.")
                control = self.controls[task_id]
                control.update(instruction)
                if arguments.get("verify"):
                    task["verify"] = arguments["verify"]
                for question_id, question in self.state["questions"].items():
                    if question["task_id"] == task_id and question["status"] == "waiting":
                        question["status"] = "superseded"
                        future = self.answers.get(question_id)
                        if future is not None and not future.done():
                            future.cancel()
                task.update(revision=control.revision, prompt=instruction)
            elif operation == "cancel":
                running = self.manager.by_id.get(task_id)
                if running is not None and not running.done():
                    running.cancel()
                task["status"] = "cancelled"
                for question_id, question in self.state["questions"].items():
                    if question["task_id"] == task_id and question["status"] == "waiting":
                        question["status"] = "cancelled"
                        future = self.answers.get(question_id)
                        if future is not None and not future.done():
                            future.cancel()
            elif operation == "priority":
                task["priority"] = arguments.get("priority", 0)
                await self.manager.prioritize(task_id, task["priority"])
            else:
                raise ValueError("지원하지 않는 작업 제어입니다.")
        else:
            raise ValueError("지원하지 않는 프로젝트 작업입니다.")
        await self.save()
        return {"status": "ok", "context": self.context()}
