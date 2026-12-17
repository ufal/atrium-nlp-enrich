"""NameTag in requests of whole sentences under NAMETAG_CHUNK_BYTES (cluster run 7678818, 16 December).

NameTag refused a whole long report's CoNLL-U in one request (HTTP 400 on 3.8 MB and 8.1 MB). The client now
sends it in requests of whole sentences under the limit, joins the results in order and tags the document in
full; the stage records a `split` note. No request reaches LINDAT here: a fake session answers as NameTag does
(`output=conll`: one `token<TAB>tag` row per surface token, a blank line between sentences).
"""

from __future__ import annotations

import sys

import pytest
import requests

from api_util import call_nametag as cn


def _sentence(n: int, words: int = 3) -> str:
    rows = [f"# sent_id = {n}", f"# text = věta {n}"]
    for i in range(1, words + 1):
        rows.append(f"{i}\tslovo{n}_{i}\tslovo\tNOUN\t_\t_\t0\troot\t_\t_")
    return "\n".join(rows)


def _conllu(sentences: int, words: int = 3) -> str:
    return "\n\n".join(_sentence(n, words) for n in range(1, sentences + 1)) + "\n\n"


class FakeNameTag:
    """Tags every surface token `O`, the first token of a sentence `B-gu`, and records each request's size."""

    def __init__(self, fail_on: int | None = None) -> None:
        self.sizes: list[int] = []
        self.fail_on = fail_on

    def post(self, url, data, timeout):
        self.sizes.append(len(data["data"].encode("utf-8")))
        if self.fail_on is not None and len(self.sizes) == self.fail_on:
            response = requests.Response()
            response.status_code = 400
            response.url = url
            return response
        out = []
        for block in cn.conllu_sentences(data["data"]):
            tokens = [
                line.split("\t")[1]
                for line in block.split("\n")
                if line and not line.startswith("#")
            ]
            out.append("\n".join(f"{t}\t{'B-gu' if i == 0 else 'O'}" for i, t in enumerate(tokens)))
        return _Answer({"model": data["model"], "result": "\n\n".join(out) + "\n\n"})


class _Answer:
    def __init__(self, payload):
        self.payload = payload
        self.status_code = 200

    def raise_for_status(self):
        return None

    def json(self):
        return self.payload


def test_sentences_are_kept_whole_and_in_order():
    text = _conllu(5)
    assert cn.conllu_sentences(text) == [_sentence(n) for n in range(1, 6)]
    chunks = cn.chunk_conllu(text, limit_bytes=len(_sentence(1).encode()) * 2 + 10)
    assert len(chunks) > 1
    assert [b for chunk in chunks for b in cn.conllu_sentences(chunk)] == cn.conllu_sentences(text)


def test_every_request_stays_under_the_limit():
    text = _conllu(40)
    limit = 1000
    fake = FakeNameTag()
    answer, n = cn.call_nametag_chunked(fake, text, "m", "u", 5, limit)
    assert n == len(fake.sizes) > 1
    assert all(size <= limit for size in fake.sizes)


def test_a_chunked_answer_equals_a_single_requests():
    text = _conllu(30)
    single, n_single = cn.call_nametag_chunked(FakeNameTag(), text, "m", "u", 5, 10**9)
    chunked, n_chunked = cn.call_nametag_chunked(FakeNameTag(), text, "m", "u", 5, 600)
    assert n_single == 1 and n_chunked > 1
    assert chunked["result"].strip() == single["result"].strip()
    assert chunked["model"] == single["model"]


def test_a_sentence_over_the_limit_goes_alone_never_cut():
    text = _sentence(1) + "\n\n" + _sentence(2, words=80) + "\n\n" + _sentence(3) + "\n\n"
    long_size = len(_sentence(2, words=80).encode())
    chunks = cn.chunk_conllu(text, limit_bytes=long_size // 2)
    assert [cn.conllu_sentences(c) for c in chunks] == [
        [_sentence(1)],
        [_sentence(2, words=80)],
        [_sentence(3)],
    ]


def test_the_pages_still_follow_the_tokens(tmp_path):
    """The joined answer is written page by page exactly as a single request's (write_tsv_files)."""
    text = _conllu(6)
    pages = [[1, 1, 1], [1, 1, 1], [2, 2, 2], [2, 2, 2], [3, 3, 3], [3, 3, 3]]
    answer, _ = cn.call_nametag_chunked(FakeNameTag(), text, "m", "u", 5, 500)
    assert cn.write_tsv_files(answer, pages, str(tmp_path), "DOC") == 3
    page2 = (tmp_path / "DOC-2.tsv").read_text(encoding="utf-8").splitlines()
    assert page2[0] == "Word\tTag\tNE" and page2[1].startswith("slovo3_1\tB-gu")


def test_a_refused_chunk_fails_the_document():
    with pytest.raises(requests.exceptions.HTTPError):
        cn.call_nametag_chunked(FakeNameTag(fail_on=2), _conllu(30), "m", "u", 5, 600)


def test_the_command_line_writes_the_request_count(tmp_path, monkeypatch):
    conllu = tmp_path / "DOC.conllu"
    conllu.write_text(_conllu(30), encoding="utf-8")
    fake = FakeNameTag()
    monkeypatch.setattr(cn, "get_robust_session", lambda retries: fake)
    requests_out = tmp_path / "requests.txt"
    argv = [
        "call_nametag.py",
        "--input",
        str(conllu),
        "--model",
        "m",
        "--output-dir",
        str(tmp_path / "NE"),
        "--url",
        "http://nametag.invalid",
        "--chunk-bytes",
        "600",
        "--requests-out",
        str(requests_out),
    ]
    monkeypatch.setattr(sys, "argv", argv)
    cn.main()
    n, limit = requests_out.read_text(encoding="utf-8").split()
    assert int(n) == len(fake.sizes) > 1 and int(limit) == 600


def test_the_default_comes_from_the_limit(monkeypatch):
    monkeypatch.setenv("NAMETAG_CHUNK_BYTES", "2500")
    assert cn.chunk_limit() == 2500
    monkeypatch.delenv("NAMETAG_CHUNK_BYTES")
    assert cn.chunk_limit() == 1000000
