import json
from pathlib import Path

import pytest
from tokenizers import Tokenizer

from app.core.tokens import TokenCounter


@pytest.fixture(scope="module")
def official_deepseek_v4() -> Tokenizer:
    resource = Path(__file__).parents[2] / "app" / "core" / "tokenizers" / "deepseek_v4.json"
    return Tokenizer.from_file(str(resource))


def test_deepseek_v4_counter_matches_official_tokenizer(official_deepseek_v4):
    counter = TokenCounter("deepseek_v4", margin_tokens=64)
    assert counter.name == "deepseek_v4"
    for text in [
        "",
        "请只回复：模型连接成功",
        "Java 数组下标越界是什么原因？请给出排查思路，但不要给出完整答案。",
        "for (int i = 0; i <= arr.length; i++) { System.out.println(arr[i]); }",
        "WA 通常是 wrong answer；先检查 loop boundary、integer overflow 和输入格式。",
    ]:
        expected = len(official_deepseek_v4.encode(text, add_special_tokens=False).ids)
        assert counter.count(text) == expected


def test_deepseek_v4_reservation_uses_rendered_payload_and_margin(official_deepseek_v4):
    counter = TokenCounter("deepseek_v4", margin_tokens=64)
    payload = {"messages": [{"role": "user", "content": "请解释数组越界"}]}
    rendered = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    expected = len(official_deepseek_v4.encode(rendered, add_special_tokens=False).ids) + 64

    estimate = counter.estimate_reservation_input(payload)

    assert estimate.tokens == expected
    assert estimate.mode == "TOKENIZER"
    assert counter.count_messages(payload) == expected


def test_tiktoken_counter_remains_available():
    counter = TokenCounter("cl100k_base", margin_tokens=32)
    assert counter.name == "cl100k_base"
    assert counter.count("hello world") > 0
