"use client";

import { useCallback, useEffect, useState } from "react";
import { Popover } from "@base-ui/react/popover";
import { ArrowDownIcon, ArrowUpIcon, ChevronDownIcon, ChevronUpIcon, PlusIcon, RouteIcon, XIcon } from "lucide-react";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Field, FieldLabel } from "@/components/ui/field";
import { Input } from "@/components/ui/input";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Skeleton } from "@/components/ui/skeleton";
import { AGENT_LABELS } from "@/components/ui/agent-toggle";
import { ModelPicker } from "@/components/model-picker";
import { MODEL_PICKER_THRESHOLD } from "@/lib/models";
import { COMPOSER_ROUTING_CHANGED, fetchRouting, fetchUsage, saveRouting, type RoutingConfig, type RoutingRung } from "@/lib/api";

const DEFAULT = "__default__";
const CUSTOM = "__custom__";
const AUTO = "";

type Usage = Awaited<ReturnType<typeof fetchUsage>>;

function agentLabel(agent: string) {
  return AGENT_LABELS[agent as keyof typeof AGENT_LABELS] ?? agent;
}

function windowUtilization(rung: RoutingRung, usage: Usage) {
  const value = usage[rung.agent]?.windows.find((window) => window.key === rung.window)?.utilization;
  return value ?? null;
}

export function RoutingEditor() {
  const [config, setConfig] = useState<RoutingConfig>();
  const [draft, setDraft] = useState<RoutingConfig>();
  const [usage, setUsage] = useState<Usage>({});
  const [selectedTier, setSelectedTier] = useState<string>();
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const [saved, setSaved] = useState(false);
  const [loadAttempt, setLoadAttempt] = useState(0);

  useEffect(() => {
    let active = true;
    void fetchRouting().then((data) => {
      if (!active) return;
      setConfig(data);
      setDraft(data);
    }, (reason: unknown) => {
      if (active) setError(String(reason));
    });
    void fetchUsage().then((data) => {
      if (active) setUsage(data);
    }, () => {});
    return () => { active = false; };
  }, [loadAttempt]);

  const save = async () => {
    if (!draft) return;
    setSaving(true);
    setError("");
    setSaved(false);
    try {
      const stored = { ...draft, ...await saveRouting({ lead: draft.lead, workers: draft.workers, tiers: draft.tiers }) };
      setConfig(stored);
      setDraft(stored);
      setSaved(true);
      window.dispatchEvent(new Event(COMPOSER_ROUTING_CHANGED));
    } catch (reason) {
      setError(String(reason));
    } finally {
      setSaving(false);
    }
  };

  const edit = useCallback((next: RoutingConfig) => {
    setDraft(next);
    setSaved(false);
    setError("");
  }, []);

  if (!draft) {
    return error ? (
      <Alert variant="destructive">
        <AlertTitle>라우팅 설정을 불러오지 못했습니다</AlertTitle>
        <AlertDescription>{error}</AlertDescription>
        <Button variant="outline" size="sm" onClick={() => { setError(""); setLoadAttempt((attempt) => attempt + 1); }}>
          다시 시도
        </Button>
      </Alert>
    ) : <Skeleton className="h-56 w-full" />;
  }

  const tiers = draft.tiers ?? [];
  const rows = draft.lead;
  const tier = selectedTier ?? tiers.find((name) => rows.some((row) => row.tier === name)) ?? tiers[0];
  const auto = tier === AUTO;
  const shown = rows.flatMap((row, index) => auto || row.tier === tier ? [{ row, index }] : []);
  const dirty = draft !== config;
  const fallback = tiers.slice(0, tiers.indexOf(tier)).reverse().filter((name) => rows.some((row) => row.tier === name));
  const availableAgents = draft.agents.filter((agent) => auto || !shown.some(({ row }) => row.agent === agent));
  const unassigned = rows.flatMap((row, index) =>
    !row.tier && availableAgents.includes(row.agent) ? [{ row, index }] : [],
  );

  const updateRows = (next: RoutingRung[]) => edit({ ...draft, lead: next });
  const replace = (index: number, row: RoutingRung) => updateRows(rows.map((entry, i) => i === index ? row : entry));
  const move = (index: number, target: number) => {
    const next = [...rows];
    [next[index], next[target]] = [next[target], next[index]];
    updateRows(next);
  };
  const updateTiers = (next: string[], from?: string, to = "") => {
    const rename = (entries: RoutingRung[]) => from === undefined ? entries
      : entries.map((row) => row.tier === from ? { ...row, tier: to } : row);
    edit({
      ...draft,
      tiers: next,
      lead: rename(draft.lead),
      workers: Object.fromEntries(Object.entries(draft.workers).map(([name, entries]) => [name, rename(entries)])),
    });
    if (from === tier && from !== undefined) setSelectedTier(to || next[0]);
  };

  return (
    <section className="flex flex-col gap-4">
      <header className="flex flex-wrap items-start justify-between gap-3">
        <div className="min-w-0 space-y-1">
          <h2 className="flex items-center gap-2 text-base font-semibold"><RouteIcon className="size-4" aria-hidden="true" /> 모델 라우팅</h2>
          <p className="text-sm text-muted-foreground">단계별로 사용할 CLI, 모델, 사용량 한도를 정하세요.</p>
        </div>
        <Button onClick={save} disabled={!dirty || saving}>
          {saving ? "저장 중…" : "라우팅 저장"}
        </Button>
      </header>
      {error && (
        <Alert variant="destructive">
          <AlertTitle>라우팅을 저장하지 못했습니다</AlertTitle>
          <AlertDescription>{error}</AlertDescription>
        </Alert>
      )}
      <fieldset disabled={saving} className="grid min-w-0 gap-4 rounded-xl border bg-card p-3 sm:p-5">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <p className="max-w-[54ch] text-sm text-muted-foreground">
            하위 에이전트는 위임한 에이전트와 같은 단계와 모델로 시작합니다. 위임할 때 단계 이름을 지정해 바꿀 수 있습니다.
          </p>
          <Popover.Root>
            <Popover.Trigger render={<Button variant="outline" className="group min-h-11 basis-full justify-between sm:basis-auto sm:min-w-60" disabled={saving} />}>
              단계 관리 <ChevronUpIcon className="size-4 group-data-[popup-open]:rotate-180" aria-hidden="true" />
            </Popover.Trigger>
            <Popover.Portal>
              <Popover.Positioner
                side="top"
                align="end"
                sideOffset={6}
                collisionPadding={12}
                collisionAvoidance={{ side: "none", align: "shift", fallbackAxisSide: "none" }}
                className="z-50"
              >
                <Popover.Popup
                  initialFocus={(interaction) => interaction === "keyboard"}
                  className="grid w-80 max-h-[var(--available-height)] max-w-[var(--available-width)] origin-[var(--transform-origin)] gap-2 overflow-y-auto overscroll-contain rounded-lg border bg-popover p-3 text-popover-foreground shadow-lg motion-safe:transition-[opacity,scale] motion-safe:duration-150 data-[starting-style]:scale-95 data-[starting-style]:opacity-0 data-[ending-style]:scale-95 data-[ending-style]:opacity-0"
                >
                  <div className="flex flex-col gap-1 pb-1">
                    <Popover.Title className="text-sm font-semibold">단계 관리</Popover.Title>
                    <Popover.Description className="text-xs text-muted-foreground">
                      위에서부터 낮은 단계입니다. 이름과 순서는 채팅의 단계 선택에도 적용됩니다.
                    </Popover.Description>
                  </div>
                  {tiers.map((name, index) => (
                    <div key={name} className="flex items-center gap-1">
                      <Input className="min-w-0" aria-label={`${index + 1}번째 단계 이름`} defaultValue={name} maxLength={64} disabled={saving}
                        onKeyDown={(event) => { if (event.key === "Enter") event.currentTarget.blur(); }}
                        onBlur={(event) => {
                          const value = event.currentTarget.value.trim();
                          if (!value || tiers.includes(value)) {
                            event.currentTarget.value = name;
                            return;
                          }
                          updateTiers(tiers.map((entry) => entry === name ? value : entry), name, value);
                        }} />
                      {([-1, 1] as const).map((offset) => (
                        <Button key={offset} size="icon-sm" variant="ghost" className="size-11 shrink-0" disabled={saving || !tiers[index + offset]}
                          aria-label={`${name} ${offset < 0 ? "위로" : "아래로"} 이동`} onClick={() => {
                            const next = [...tiers];
                            [next[index], next[index + offset]] = [next[index + offset], next[index]];
                            updateTiers(next);
                          }}>{offset < 0 ? <ArrowUpIcon /> : <ArrowDownIcon />}</Button>
                      ))}
                      <Button size="icon-sm" variant="ghost" className="size-11 shrink-0" disabled={saving || tiers.length < 2} aria-label={`${name} 삭제`}
                        title="연결된 CLI는 기본 자동 라우팅에 남습니다"
                        onClick={() => updateTiers(tiers.filter((entry) => entry !== name), name)}><XIcon /></Button>
                    </div>
                  ))}
                  <Button variant="outline" size="sm" className="w-fit" disabled={saving} onClick={() => {
                    let number = tiers.length + 1;
                    while (tiers.includes(`단계 ${number}`)) number++;
                    const name = `단계 ${number}`;
                    updateTiers([...tiers, name]);
                    setSelectedTier(name);
                  }}><PlusIcon /> 단계 추가</Button>
                </Popover.Popup>
              </Popover.Positioner>
            </Popover.Portal>
          </Popover.Root>
        </div>

        <div className="flex flex-wrap gap-1.5 border-b pb-3" role="group" aria-label="라우팅 단계 선택">
          {[...tiers, AUTO].map((name) => (
            <Button key={name} variant={tier === name ? "default" : "outline"} size="sm"
              className="min-h-11 max-w-full" aria-pressed={tier === name} onClick={() => setSelectedTier(name)}>
              <span className="truncate">{name === AUTO ? "기본 자동" : name}</span>
              {name !== AUTO && <span className="tabular-nums opacity-75">{rows.filter((row) => row.tier === name).length}</span>}
            </Button>
          ))}
        </div>

        <div className="space-y-1">
          <h3 className="break-words text-sm font-semibold">{auto ? "기본 자동 라우팅" : `${tier} 단계`}</h3>
          <p className="break-words text-sm text-muted-foreground">
            {auto ? "채팅에서 단계를 고르지 않으면 위에서부터 시도합니다. 모두 한도에 도달하면 마지막으로 켜진 CLI를 사용합니다."
              : "CLI를 위에서부터 시도합니다. 채팅에서 선택한 CLI가 이 단계에 있으면 우선합니다."}
          </p>
          {!auto && <p className="break-words text-sm text-muted-foreground">
            {fallback.length ? `사용 가능한 CLI가 없을 때 내려가는 순서 · ${fallback.join(" → ")}` : "사용 가능한 CLI가 없을 때 연결된 하위 단계가 없습니다."}
          </p>}
        </div>

        {shown.length ? (
          <ol className="grid gap-2">
            {shown.map(({ row, index }, position) => (
              <li key={index}>
                <RouteRow row={row} position={position} config={draft} usage={usage}
                  agents={auto && !row.tier ? draft.agents : draft.agents.filter((agent) =>
                    !rows.some((other, otherIndex) => otherIndex !== index && other.tier === row.tier && other.agent === agent))}
                  tiers={tiers.filter((name) => !rows.some((other, otherIndex) => otherIndex !== index && other.tier === name && other.agent === row.agent))}
                  onChange={(next) => replace(index, next)}
                  onUp={position > 0 ? () => move(index, shown[position - 1].index) : undefined}
                  onDown={position + 1 < shown.length ? () => move(index, shown[position + 1].index) : undefined}
                  onRemove={rows.length > 1 ? () => updateRows(rows.filter((_, i) => i !== index)) : undefined} />
              </li>
            ))}
          </ol>
        ) : <p className="rounded-lg border border-dashed p-4 text-sm text-muted-foreground">이 단계에 연결된 CLI가 없습니다.</p>}

        <div className="flex flex-wrap items-center gap-2">
          <Button variant="outline" size="sm" disabled={!availableAgents.length} onClick={() => {
            const agent = availableAgents.find((name) => !draft.disabled_agents?.includes(name)) ?? availableAgents[0];
            updateRows([...rows, { agent, tier: auto ? "" : tier, model: "", effort: "", window: "", utilization: null }]);
          }}><PlusIcon /> CLI 추가</Button>
          {!auto && unassigned.length > 0 && (
            <Select value={null} onValueChange={(value) => {
              const entry = unassigned.find(({ index }) => String(index) === value);
              if (entry) replace(entry.index, { ...entry.row, tier });
            }}>
              <SelectTrigger aria-label="기존 CLI 규칙 연결" className="max-w-full"><SelectValue placeholder="기존 CLI 규칙 연결" /></SelectTrigger>
              <SelectContent>
                {unassigned.map(({ row, index }) => <SelectItem key={index} value={String(index)}>
                  {agentLabel(row.agent)} · {row.model || "기본 모델"}
                </SelectItem>)}
              </SelectContent>
            </Select>
          )}
        </div>
      </fieldset>
      <div className="flex items-center justify-between gap-2">
        <p role="status" className="text-sm text-muted-foreground">{dirty ? "저장하지 않은 변경사항이 있습니다." : saved ? "저장됨 · 다음 요청부터 적용됩니다." : ""}</p>
        {dirty && <Button variant="ghost" size="sm" disabled={saving} onClick={() => {
          setDraft(config);
          setSelectedTier(undefined);
          setError("");
          setSaved(false);
        }}>변경 취소</Button>}
      </div>
    </section>
  );
}

function RouteRow({ row, position, config, usage, agents, tiers, onChange, onUp, onDown, onRemove }: {
  row: RoutingRung;
  position: number;
  config: RoutingConfig;
  usage: Usage;
  agents: string[];
  tiers: string[];
  onChange: (row: RoutingRung) => void;
  onUp?: () => void;
  onDown?: () => void;
  onRemove?: () => void;
}) {
  const [customModel, setCustomModel] = useState(false);
  const agentWindows = config.windows.filter((window) => config.windows_by_agent?.[row.agent]?.includes(window.key) ?? true);
  const models = config.models?.[row.agent] ?? [];
  const efforts = config.efforts[row.agent] ?? [];
  const disabled = config.disabled_agents?.includes(row.agent);
  const used = windowUtilization(row, usage);
  const percent = used === null ? null : Math.round(used * 100);
  const threshold = row.utilization == null ? null : Math.round(row.utilization * 100);
  const over = used !== null && row.utilization !== null && used >= row.utilization;

  return (
    <details className="group rounded-lg border bg-background">
      <summary className="flex min-h-14 cursor-pointer list-none items-center gap-2 px-3 py-2 [&::-webkit-details-marker]:hidden">
        <div className="min-w-0 flex-1">
          <span className="block truncate text-sm font-medium">{position + 1}. {agentLabel(row.agent)} · {row.model || "기본 모델"}</span>
          <span className="block truncate text-xs text-muted-foreground">
            {[row.tier, row.effort, row.window && threshold !== null
              ? `${agentWindows.find((window) => window.key === row.window)?.label ?? row.window} · ${percent === null ? "측정 전" : `${percent}% 사용`} / ${threshold}% 전환`
              : "사용량 조건 없음"].filter(Boolean).join(" · ")}
          </span>
        </div>
        {disabled ? <Badge variant="outline">꺼짐</Badge> : over ? <Badge variant="secondary">한도 도달</Badge> : null}
        <ChevronDownIcon className="size-4 shrink-0 group-open:rotate-180" aria-hidden="true" />
      </summary>
      <div className="grid min-w-0 gap-3 border-t p-3 sm:grid-cols-2">
        <Field>
          <FieldLabel>CLI</FieldLabel>
          <Select value={row.agent} onValueChange={(agent) => {
            if (!agent || agent === row.agent) return;
            setCustomModel(false);
            onChange({ ...row, agent, model: "", effort: "", window: "", utilization: null });
          }}>
            <SelectTrigger aria-label="CLI"><SelectValue>{agentLabel(row.agent)}</SelectValue></SelectTrigger>
            <SelectContent>{agents.map((agent) => <SelectItem key={agent} value={agent}>
              {agentLabel(agent)}{config.disabled_agents?.includes(agent) ? " · 꺼짐" : ""}
            </SelectItem>)}</SelectContent>
          </Select>
        </Field>
        <Field>
          <FieldLabel>모델</FieldLabel>
          {customModel || (row.model && !models.includes(row.model)) ? (
            <Input autoFocus={customModel} aria-label="모델 이름" placeholder="CLI 기본값" value={row.model}
              onChange={(event) => onChange({ ...row, model: event.target.value })}
              onBlur={() => { if (!row.model.trim()) setCustomModel(false); }} />
          ) : models.length > MODEL_PICKER_THRESHOLD ? (
            <ModelPicker label="모델" value={row.model} models={models}
              onChange={(model) => onChange({ ...row, model })} onCustom={() => setCustomModel(true)} />
          ) : (
            <Select value={row.model || DEFAULT} onValueChange={(value) => {
              if (value === CUSTOM) setCustomModel(true);
              else if (value) onChange({ ...row, model: value === DEFAULT ? "" : value });
            }}>
              <SelectTrigger aria-label="모델"><SelectValue>{row.model || "CLI 기본값"}</SelectValue></SelectTrigger>
              <SelectContent>
                <SelectItem value={DEFAULT}>CLI 기본값</SelectItem>
                {models.map((model) => <SelectItem key={model} value={model}>{model}</SelectItem>)}
                <SelectItem value={CUSTOM}>직접 입력…</SelectItem>
              </SelectContent>
            </Select>
          )}
        </Field>
        <Field>
          <FieldLabel>연결된 단계</FieldLabel>
          <Select value={row.tier ? `tier:${row.tier}` : DEFAULT} onValueChange={(value) => {
            if (value) onChange({ ...row, tier: value === DEFAULT ? "" : value.slice(5) });
          }}>
            <SelectTrigger aria-label="연결된 단계"><SelectValue>{row.tier || "기본 자동에서만 사용"}</SelectValue></SelectTrigger>
            <SelectContent>
              <SelectItem value={DEFAULT}>기본 자동에서만 사용</SelectItem>
              {tiers.map((tier) => <SelectItem key={tier} value={`tier:${tier}`}>{tier}</SelectItem>)}
            </SelectContent>
          </Select>
        </Field>
        {efforts.length > 0 && <Field>
          <FieldLabel>모델 사고 강도</FieldLabel>
          <Select value={row.effort || DEFAULT} onValueChange={(value) => {
            if (value) onChange({ ...row, effort: value === DEFAULT ? "" : value });
          }}>
            <SelectTrigger aria-label="모델 사고 강도"><SelectValue>{row.effort || "CLI 기본값"}</SelectValue></SelectTrigger>
            <SelectContent>
              <SelectItem value={DEFAULT}>CLI 기본값</SelectItem>
              {efforts.map((effort) => <SelectItem key={effort} value={effort}>{effort}</SelectItem>)}
            </SelectContent>
          </Select>
        </Field>}
        {(agentWindows.length > 0 || row.window) && <>
          <Field>
            <FieldLabel>사용량 기간</FieldLabel>
            <Select value={row.window || DEFAULT} onValueChange={(value) => {
              if (value) onChange({ ...row, window: value === DEFAULT ? "" : value,
                utilization: value === DEFAULT ? null : row.utilization ?? 0.8 });
            }}>
              <SelectTrigger aria-label="사용량 기간"><SelectValue>{agentWindows.find((window) => window.key === row.window)?.label ?? (row.window || "조건 없음")}</SelectValue></SelectTrigger>
              <SelectContent>
                <SelectItem value={DEFAULT}>조건 없음</SelectItem>
                {agentWindows.map((window) => <SelectItem key={window.key} value={window.key}>{window.label}</SelectItem>)}
              </SelectContent>
            </Select>
          </Field>
          {!!row.window && <Field>
            <FieldLabel>다음 CLI로 전환할 사용률 (%)</FieldLabel>
            <Input type="number" min={0} max={100} value={threshold ?? ""} aria-label="전환할 사용률 (%)"
              onChange={(event) => onChange({ ...row, utilization: event.target.value === "" ? null : Math.max(0, Math.min(100, event.target.valueAsNumber)) / 100 })}
              onBlur={() => { if (row.utilization === null) onChange({ ...row, window: "" }); }} />
          </Field>}
        </>}
        <div className="flex flex-wrap gap-1 sm:col-span-2">
          <Button size="sm" variant="ghost" disabled={!onUp} onClick={onUp}><ArrowUpIcon /> 위로</Button>
          <Button size="sm" variant="ghost" disabled={!onDown} onClick={onDown}><ArrowDownIcon /> 아래로</Button>
          <Button size="sm" variant="ghost" disabled={!onRemove} onClick={onRemove} className="ml-auto text-destructive"><XIcon /> 삭제</Button>
        </div>
      </div>
    </details>
  );
}
