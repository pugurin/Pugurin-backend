"""답 글이 실제로 나가는 추천 카드 개수와 맞는다(지어낸 ID·중복·6개 초과로 빠진 만큼 글도 고친다)."""

from uuid import uuid4

import pytest

from app.services.agent_tools import reply_count_matches
from tests.test_agent import ScriptedModel, call, chat, client_with, last_result


def search(_):
    return call("search_complexes", area="해운대", limit=3)


def recommend_with_fake(reply: str):
    """검색 결과 1개 + 지어낸 ID 1개를 추천하고, 2곳이라고 쓴다."""

    def step(messages):
        first = last_result(messages)["complexes"][0]["complex_id"]
        return call(
            "recommend",
            items=[
                {"kind": "complex", "id": first, "reason": "최근 거래"},
                {"kind": "complex", "id": str(uuid4()), "reason": "지어낸 단지"},
            ],
            reply=reply,
        )

    return step


def test_rejected_ids_send_the_model_back_to_rewrite_the_reply():
    model = ScriptedModel(
        search, recommend_with_fake("해운대구에서 2곳을 골랐어요."), final="해운대구에서 1곳을 골랐어요."
    )
    with client_with(model) as c:
        body = chat(c, "해운대 아파트").json()["data"]
    assert len(body["recommendations"]) == 1
    assert body["reply"] == "해운대구에서 1곳을 골랐어요."
    # 지름길을 타지 않고 한 번 더 불렀고, 몇 개가 남았는지 알려 줬다
    assert len(model.calls) == 3
    result = last_result(model.calls[2][0])
    assert result["accepted"] == 1 and result["dropped"] == 1
    assert "다시" in result["message"]


def test_reply_with_wrong_count_falls_back_to_the_real_count():
    model = ScriptedModel(search, recommend_with_fake("해운대구에서 2곳을 골랐어요."), final="두 곳을 골랐어요.")
    with client_with(model) as c:
        body = chat(c, "해운대 아파트").json()["data"]
    assert len(body["recommendations"]) == 1
    assert "1개" in body["reply"]
    assert "두 곳" not in body["reply"] and "2곳" not in body["reply"]


def test_all_rejected_never_claims_it_found_something():
    def recommend_only_fakes(_):
        return call(
            "recommend",
            items=[{"kind": "complex", "id": str(uuid4()), "reason": "지어냄"}] * 1,
            reply="해운대구에서 1곳을 골랐어요.",
        )

    model = ScriptedModel(search, recommend_only_fakes, final="해운대구에서 1곳을 골랐어요.")
    with client_with(model) as c:
        body = chat(c, "해운대 아파트").json()["data"]
    assert body["recommendations"] == []
    assert "찾지 못했어요" in body["reply"]


def test_matching_count_keeps_the_two_call_shortcut():
    def recommend_two(messages):
        ids = [c["complex_id"] for c in last_result(messages)["complexes"]][:2]
        return call(
            "recommend",
            items=[{"kind": "complex", "id": i, "reason": "최근 거래"} for i in ids],
            reply="해운대구에서 두 곳을 골랐어요.",
        )

    model = ScriptedModel(search, recommend_two, final="쓰이면 안 돼요")
    with client_with(model) as c:
        body = chat(c, "해운대 아파트").json()["data"]
    assert len(model.calls) == 2
    assert body["reply"] == "해운대구에서 두 곳을 골랐어요."


def test_rewrite_is_asked_only_once_then_keeps_cards_with_fallback():
    def fake_again(messages):
        return recommend_with_fake("해운대구에서 2곳을 골랐어요.")(search_messages)

    search_messages: list = []

    def search_and_keep(messages):
        return search(messages)

    def first(messages):
        search_messages[:] = messages
        return recommend_with_fake("해운대구에서 2곳을 골랐어요.")(messages)

    model = ScriptedModel(search_and_keep, first, fake_again, fake_again, fake_again, final="쓰이면 안 돼요")
    with client_with(model) as c:
        body = chat(c, "해운대 아파트").json()["data"]
    assert len(model.calls) == 3  # 검색 → 추천(빠짐, 다시 쓰라고 함) → 또 빠지면 끝
    assert len(body["recommendations"]) == 1
    assert "1개" in body["reply"]


def test_rewrite_without_items_keeps_the_valid_cards():
    model = ScriptedModel(
        search,
        recommend_with_fake("해운대구에서 2곳을 골랐어요."),
        lambda _: call("recommend", items=[], reply="해운대구에서 1곳을 골랐어요."),
        final="쓰이면 안 돼요",
    )
    with client_with(model) as c:
        body = chat(c, "해운대 아파트").json()["data"]
    assert len(body["recommendations"]) == 1
    assert body["reply"] == "해운대구에서 1곳을 골랐어요."


def test_all_dropped_says_it_could_not_pick_not_that_nothing_matched_the_region():
    def only_fakes(_):
        return call(
            "recommend", items=[{"kind": "complex", "id": str(uuid4()), "reason": "지어냄"}], reply="1곳이에요."
        )

    model = ScriptedModel(search, only_fakes, only_fakes, final="1곳이에요.")
    with client_with(model) as c:
        body = chat(c, "해운대 아파트").json()["data"]
    assert body["recommendations"] == []
    assert "추천할 곳을 찾지 못했어요" in body["reply"]


@pytest.mark.parametrize(
    ("text", "count", "ok"),
    [
        ("해운대구에서 2곳을 골랐어요.", 2, True),
        ("해운대구에서 2곳을 골랐어요.", 1, False),
        ("세 곳을 추천해요.", 3, True),
        ("단지 3개를 골랐어요.", 2, False),
        ("경매 물건 2건이에요.", 2, True),
        ("4개 단지를 찾았어요.", 4, True),
        ("최근 3개월 거래로 찾았어요. 두 곳이에요.", 2, True),  # '3개월'은 개수가 아니다
        ("방 3개짜리 아파트를 찾았어요.", 1, True),  # 집 개수가 아닌 숫자는 보지 않는다
        ("조건에 맞는 곳을 골랐어요.", 5, True),  # 숫자가 없으면 그대로
        ("1곳은 매매, 2곳은 전세예요.", 3, True),  # 나눠 말하면 판단하지 않는다(합이 맞을 수 있다)
        # 리뷰에서 찾은 오탐: 형용사 끝의 '한'·'전세'의 '세'·방 개수·거래 건수는 집 개수가 아니다
        ("교통이 편리한 곳으로 골랐어요.", 3, True),
        ("최근 거래가 활발한 곳을 추천해요.", 4, True),
        ("조용한 곳을 원하시면 말씀해 주세요.", 2, True),
        ("전세 곳곳에 매물이 있어요.", 2, True),
        ("방 3개 아파트로 골랐어요.", 2, True),
        ("이 아파트는 15건 거래됐어요.", 1, True),
        ("이 아파트 15건 거래됐어요.", 1, True),
        ("저렴한 곳 위주로 3곳을 골랐어요.", 2, False),  # 형용사를 빼면 '3곳'만 남는다
        ("아파트 2채를 골랐어요.", 1, False),  # '채'도 집 개수다
        ("두 채를 찾았어요.", 2, True),
    ],
)
def test_reply_count_matches(text, count, ok):
    assert reply_count_matches(text, count) is ok
