"""Offline ranking evaluation baseline (§23, measurement BEFORE any ranking change).

Measured baseline ranks (CURRENT unmodified ranking, limit=5, threshold 0.15):
  query                                | expected top-1      | rank | source   | scores
  "things I saved about sleeping"      | sleep note          | 1    | semantic | 1.0 above, nap 0.89 above, rest below
  "python learning"                    | programming note    | 1    | semantic | 1.0 above, AI 0.71 above, nap 0.45 above
  "money budget"                       | finance note        | 1    | semantic | 1.0 above, rest below
  "workout routine"                    | fitness note        | 1    | both     | 1.0 above + LIKE hit (deduped)
  "german university application"      | university note     | 1    | semantic | 1.0 above, rest below
  "xylophonist"                        | keyword vault note  | 1    | LIKE     | query vec far (<=0.15), LIKE surfaces it
  "quantum knitting patterns for mars" | None (no results)   | -    | neither  | all <=0.15, LIKE empty

Notes: 10 seeded notes, 8 with embeddings / 2 without. FakeEmbed is a fixed
dict lookup (deterministic, no network, no randomness). LIKE uses full-query
substring match, so differently-worded semantic queries get no LIKE help
except the designed both/LIKE-only cases. Merge order checked per query:
vector hits (score desc) first, LIKE-only appended, capped at limit.
"""

import pytest

from note124 import store
from note124.embeddings import cosine_similarity
from note124.search import VECTOR_SCORE_THRESHOLD, search_notes

USER = "eval_user"
LIMIT = 5

# --- fixed unit-ish vectors (6-dim) ---
V_SLEEP = [1.0, 0.0, 0.0, 0.0, 0.0, 0.0]
V_PROG = [0.0, 1.0, 0.0, 0.0, 0.0, 0.0]
V_FIN = [0.0, 0.0, 1.0, 0.0, 0.0, 0.0]
V_FIT = [0.0, 0.0, 0.0, 1.0, 0.0, 0.0]
V_UNI = [0.0, 0.0, 0.0, 0.0, 1.0, 0.0]
V_EXTRA = [0.0, 0.0, 0.0, 0.0, 0.0, 1.0]
V_AI_MIX = [0.0, 0.70710678, 0.0, 0.0, 0.0, 0.70710678]
V_NAP_CLOSE = [0.89442719, 0.4472136, 0.0, 0.0, 0.0, 0.0]

Q_SLEEP = "things I saved about sleeping"
Q_PROG = "python learning"
Q_FIN = "money budget"
Q_FIT = "workout routine"
Q_UNI = "german university application"
Q_KEYWORD = "xylophonist"
Q_NOMATCH = "quantum knitting patterns for mars"

# FakeEmbed stub: hand-designed fixed vectors, deterministic, no network.
QUERY_VECS = {
    Q_SLEEP: [1.0, 0.0, 0.0, 0.0, 0.0, 0.0],
    Q_PROG: [0.0, 1.0, 0.0, 0.0, 0.0, 0.0],
    Q_FIN: [0.0, 0.0, 1.0, 0.0, 0.0, 0.0],
    Q_FIT: [0.0, 0.0, 0.0, 1.0, 0.0, 0.0],
    Q_UNI: [0.0, 0.0, 0.0, 0.0, 1.0, 0.0],
    Q_KEYWORD: [0.0, -1.0, 0.0, 0.0, 0.0, 0.0],
    Q_NOMATCH: [-1.0, 0.0, 0.0, 0.0, 0.0, 0.0],
}


def fake_embed(text: str) -> list[float]:
    return list(QUERY_VECS.get(text, [-1.0, 0.0, 0.0, 0.0, 0.0, 0.0]))


@pytest.fixture()
def seeded():
    conn = store.init_db(":memory:")
    try:
        ids = {}
        ids["sleep"] = store.save_note(
            conn,
            user_id=USER,
            title="Night rest log",
            summary="Early bedtime and dark room helped deep rest.",
            original_content=(
                "Went to bed at 10pm, kept phone away, "
                "woke up refreshed after eight hours of slumber."
            ),
            tags=["sleep", "health"],
            embedding=V_SLEEP,
            created_at="2024-01-01T10:00:00Z",
        )
        ids["prog"] = store.save_note(
            conn,
            user_id=USER,
            title="Python study notes",
            summary="Practiced loops and functions from tutorial.",
            original_content=(
                "Studied defining functions, for loops over lists, "
                "and handling dictionaries in scripts."
            ),
            tags=["python", "coding"],
            embedding=V_PROG,
            created_at="2024-01-02T10:00:00Z",
        )
        ids["uni"] = store.save_note(
            conn,
            user_id=USER,
            title="Munich uni paperwork",
            summary="Gathered transcripts and language proof for admission.",
            original_content=(
                "Need to submit bachelor certificate, motivation letter, "
                "and housing form before the July deadline for Bavaria enrollment."
            ),
            tags=["university", "germany"],
            embedding=V_UNI,
            created_at="2024-01-03T10:00:00Z",
        )
        ids["fit"] = store.save_note(
            conn,
            user_id=USER,
            title="Gym plan",
            summary="Strength sessions three times a week.",
            original_content=(
                "My current workout routine is squats on Monday, "
                "pushups on Wednesday, and a long run on Saturday."
            ),
            tags=["fitness", "gym"],
            embedding=V_FIT,
            created_at="2024-01-04T10:00:00Z",
        )
        ids["fin"] = store.save_note(
            conn,
            user_id=USER,
            title="Monthly spending review",
            summary="Tracked groceries and rent against plan.",
            original_content=(
                "Compared grocery bills and rent payments to the monthly "
                "allowance and set aside savings."
            ),
            tags=["money", "finance"],
            embedding=V_FIN,
            created_at="2024-01-05T10:00:00Z",
        )
        ids["ai"] = store.save_note(
            conn,
            user_id=USER,
            title="Transformer reading",
            summary="Attention layers and token mixing notes.",
            original_content=(
                "Read about self-attention maps, pretraining objectives, and evaluation harnesses."
            ),
            tags=["ai", "ml"],
            embedding=V_AI_MIX,
            created_at="2024-01-06T10:00:00Z",
        )
        ids["personal"] = store.save_note(
            conn,
            user_id=USER,
            title="Grocery list",
            summary="Weekly shop items.",
            original_content="Milk, eggs, bread, apples, and coffee beans for the week.",
            tags=["personal", "shopping"],
            embedding=None,
            created_at="2024-01-07T10:00:00Z",
        )
        ids["nap"] = store.save_note(
            conn,
            user_id=USER,
            title="Nap experiment",
            summary="Twenty minute afternoon doze trial.",
            original_content=(
                "Tried a short afternoon snooze with an eye mask and felt alert afterwards."
            ),
            tags=["nap", "rest"],
            embedding=V_NAP_CLOSE,
            created_at="2024-01-08T10:00:00Z",
        )
        ids["keyword"] = store.save_note(
            conn,
            user_id=USER,
            title="Rare word vault",
            summary="Uncommon term collection.",
            original_content=(
                "My friend the xylophonist played an encore at the harbor concert last June."
            ),
            tags=["vault", "words"],
            embedding=V_EXTRA,
            created_at="2024-01-09T10:00:00Z",
        )
        ids["receipt"] = store.save_note(
            conn,
            user_id=USER,
            title="Receipt scan",
            summary="Coffee receipt saved.",
            original_content="Oat latte purchase downtown, kept for expense history.",
            tags=["receipts"],
            embedding=None,
            created_at="2024-01-10T10:00:00Z",
        )
        yield conn, ids
    finally:
        conn.close()


def _ids(results) -> list[int]:
    return [int(r["id"]) for r in results]


def _like_ids(conn, query: str) -> list[int]:
    rows = store.search_notes_like(conn, USER, query, limit=LIMIT)
    return [int(r["id"]) for r in rows]


def _score(query: str, vec: list[float]) -> float:
    return cosine_similarity(QUERY_VECS[query], vec)


def _check_merge(conn, query: str, results, vector_ordered: list[int]):
    like = _like_ids(conn, query)
    expected = list(vector_ordered)
    for lid in like:
        if lid not in expected:
            expected.append(lid)
    expected = expected[:LIMIT]
    assert _ids(results) == expected


def test_sleep_query_semantic_only(seeded):
    conn, ids = seeded
    # score behavior: top above threshold, distractors split
    assert _score(Q_SLEEP, V_SLEEP) > VECTOR_SCORE_THRESHOLD
    assert _score(Q_SLEEP, V_NAP_CLOSE) > VECTOR_SCORE_THRESHOLD
    assert _score(Q_SLEEP, V_FIN) <= VECTOR_SCORE_THRESHOLD
    assert _score(Q_SLEEP, V_EXTRA) <= VECTOR_SCORE_THRESHOLD
    # LIKE contributes nothing (differently worded)
    assert _like_ids(conn, Q_SLEEP) == []
    results = search_notes(conn, USER, Q_SLEEP, limit=LIMIT, embed_fn=fake_embed)
    result_ids = _ids(results)
    assert result_ids[0] == ids["sleep"]
    assert result_ids.index(ids["sleep"]) + 1 == 1  # rank 1
    assert result_ids.index(ids["nap"]) + 1 == 2  # close distractor second
    _check_merge(conn, Q_SLEEP, results, [ids["sleep"], ids["nap"]])


def test_prog_query_semantic_only(seeded):
    conn, ids = seeded
    assert _score(Q_PROG, V_PROG) > VECTOR_SCORE_THRESHOLD
    assert _score(Q_PROG, V_AI_MIX) > VECTOR_SCORE_THRESHOLD
    assert _score(Q_PROG, V_NAP_CLOSE) > VECTOR_SCORE_THRESHOLD
    assert _score(Q_PROG, V_FIN) <= VECTOR_SCORE_THRESHOLD
    assert _like_ids(conn, Q_PROG) == []
    results = search_notes(conn, USER, Q_PROG, limit=LIMIT, embed_fn=fake_embed)
    result_ids = _ids(results)
    assert result_ids[0] == ids["prog"]
    assert result_ids.index(ids["prog"]) + 1 == 1
    assert result_ids.index(ids["ai"]) + 1 == 2
    assert result_ids.index(ids["nap"]) + 1 == 3
    _check_merge(conn, Q_PROG, results, [ids["prog"], ids["ai"], ids["nap"]])


def test_finance_query_semantic_only(seeded):
    conn, ids = seeded
    assert _score(Q_FIN, V_FIN) > VECTOR_SCORE_THRESHOLD
    assert _score(Q_FIN, V_PROG) <= VECTOR_SCORE_THRESHOLD
    assert _score(Q_FIN, V_AI_MIX) <= VECTOR_SCORE_THRESHOLD
    assert _like_ids(conn, Q_FIN) == []
    results = search_notes(conn, USER, Q_FIN, limit=LIMIT, embed_fn=fake_embed)
    result_ids = _ids(results)
    assert result_ids[0] == ids["fin"]
    assert result_ids.index(ids["fin"]) + 1 == 1
    _check_merge(conn, Q_FIN, results, [ids["fin"]])


def test_fitness_query_both_paths(seeded):
    conn, ids = seeded
    assert _score(Q_FIT, V_FIT) > VECTOR_SCORE_THRESHOLD
    assert _score(Q_FIT, V_SLEEP) <= VECTOR_SCORE_THRESHOLD
    like = _like_ids(conn, Q_FIT)
    assert like == [ids["fit"]]  # LIKE contributed (verbatim phrase in content)
    results = search_notes(conn, USER, Q_FIT, limit=LIMIT, embed_fn=fake_embed)
    result_ids = _ids(results)
    assert result_ids[0] == ids["fit"]
    assert result_ids.index(ids["fit"]) + 1 == 1
    assert result_ids.count(ids["fit"]) == 1  # deduped across vector + LIKE
    _check_merge(conn, Q_FIT, results, [ids["fit"]])


def test_university_query_semantic_only(seeded):
    conn, ids = seeded
    assert _score(Q_UNI, V_UNI) > VECTOR_SCORE_THRESHOLD
    assert _score(Q_UNI, V_SLEEP) <= VECTOR_SCORE_THRESHOLD
    assert _score(Q_UNI, V_FIN) <= VECTOR_SCORE_THRESHOLD
    assert _like_ids(conn, Q_UNI) == []
    results = search_notes(conn, USER, Q_UNI, limit=LIMIT, embed_fn=fake_embed)
    result_ids = _ids(results)
    assert result_ids[0] == ids["uni"]
    assert result_ids.index(ids["uni"]) + 1 == 1
    _check_merge(conn, Q_UNI, results, [ids["uni"]])


def test_keyword_only_like_surfaces(seeded):
    conn, ids = seeded
    # embedding far: query vec scores below threshold vs every stored vector
    for vec in (V_SLEEP, V_PROG, V_FIN, V_FIT, V_UNI, V_EXTRA, V_AI_MIX, V_NAP_CLOSE):
        assert _score(Q_KEYWORD, vec) <= VECTOR_SCORE_THRESHOLD
    like = _like_ids(conn, Q_KEYWORD)
    assert like == [ids["keyword"]]  # LIKE contributed
    results = search_notes(conn, USER, Q_KEYWORD, limit=LIMIT, embed_fn=fake_embed)
    result_ids = _ids(results)
    assert result_ids[0] == ids["keyword"]
    assert result_ids.index(ids["keyword"]) + 1 == 1
    _check_merge(conn, Q_KEYWORD, results, [])


def test_no_match_returns_empty(seeded):
    conn, _ids_map = seeded
    for vec in (V_SLEEP, V_PROG, V_FIN, V_FIT, V_UNI, V_EXTRA, V_AI_MIX, V_NAP_CLOSE):
        assert _score(Q_NOMATCH, vec) <= VECTOR_SCORE_THRESHOLD
    assert _like_ids(conn, Q_NOMATCH) == []
    results = search_notes(conn, USER, Q_NOMATCH, limit=LIMIT, embed_fn=fake_embed)
    assert results == []
    _check_merge(conn, Q_NOMATCH, results, [])


def test_prog_query_with_tag_filter_flips_top1(seeded):
    """Filter-only case: tag narrows vector hits without any scoring change."""
    conn, ids = seeded
    keep = search_notes(conn, USER, Q_PROG, limit=LIMIT, embed_fn=fake_embed, tag="python")
    assert _ids(keep)[0] == ids["prog"]
    flipped = search_notes(conn, USER, Q_PROG, limit=LIMIT, embed_fn=fake_embed, tag="ai")
    assert _ids(flipped)[0] == ids["ai"]
    assert ids["prog"] not in _ids(flipped)


def test_sleep_query_with_tag_filter(seeded):
    """Filter-only case: exact tag membership selects sleep vs nap."""
    conn, ids = seeded
    sleep_only = search_notes(conn, USER, Q_SLEEP, limit=LIMIT, embed_fn=fake_embed, tag="sleep")
    assert _ids(sleep_only) == [ids["sleep"]]
    nap_only = search_notes(conn, USER, Q_SLEEP, limit=LIMIT, embed_fn=fake_embed, tag="rest")
    assert _ids(nap_only) == [ids["nap"]]


def test_keyword_like_with_tag_filter(seeded):
    """Filter-only case: LIKE fallback honors the same exact tag filter."""
    conn, ids = seeded
    kept = search_notes(conn, USER, Q_KEYWORD, limit=LIMIT, embed_fn=fake_embed, tag="vault")
    assert _ids(kept)[0] == ids["keyword"]
    dropped = search_notes(
        conn, USER, Q_KEYWORD, limit=LIMIT, embed_fn=fake_embed, tag="no-such-tag"
    )
    assert dropped == []
