from packages.memory.conversation import CONTEXT_LIMIT, ConversationContext, estimate_tokens


def test_large_history_is_compacted_before_handoff():
    context = ConversationContext()
    for turn_id in range(1, 21):
        context.add(turn_id, "worker", "earlier request", "이전 작업 결과 " * 4000)
    request = "[PROJECT STATE]\n" + "최신 작업 상태 " * 1500
    attached = context.attach(request)

    assert context.summary
    assert context.through > 0
    assert request in attached
    assert estimate_tokens(attached) <= CONTEXT_LIMIT + 100
    assert context.meter(request=request)["limit"] == 32_000


def test_current_request_is_preserved_when_it_exceeds_history_budget():
    context = ConversationContext()
    context.add(1, "worker", "old request", "old response " * 1000)
    request = "현재 요청 " * 20000

    attached = context.attach(request)

    assert request in attached
    assert not context.recent
    assert estimate_tokens(context.summary) <= 6_000
