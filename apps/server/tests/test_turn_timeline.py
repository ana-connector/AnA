from packages.orchestrator.timeline import TurnTimeline


def test_text_tool_text_order_and_tool_decision_update():
    timeline = TurnTimeline()
    timeline.append_text("before ")
    timeline.append_text("tool")
    timeline.append_tool({"tool_use_id": "call-1", "verdict": "pending"})
    timeline.append_text("after")
    timeline.append_tool({"tool_use_id": "call-1", "verdict": "allow"})

    assert timeline.blocks == [
        {"kind": "text", "text": "before tool"},
        {"kind": "tool", "tool": {"tool_use_id": "call-1", "verdict": "allow"}},
        {"kind": "text", "text": "after"},
    ]


def test_reasoning_keeps_its_place_between_tool_calls():
    timeline = TurnTimeline()
    timeline.append_reasoning("first")
    timeline.append_reasoning("continued")
    timeline.append_tool({"tool_use_id": "one"})
    timeline.append_reasoning("second")
    timeline.append_tool({"tool_use_id": "two"})
    timeline.append_text("answer")
    assert timeline.blocks == [
        {"kind": "reasoning", "text": "first\n\ncontinued"},
        {"kind": "tool", "tool": {"tool_use_id": "one"}},
        {"kind": "reasoning", "text": "second"},
        {"kind": "tool", "tool": {"tool_use_id": "two"}},
        {"kind": "text", "text": "answer"},
    ]
