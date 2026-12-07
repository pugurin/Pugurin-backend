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
    ],
)
def test_reply_count_matches(text, count, ok):
    assert reply_count_matches(text, count) is ok
