"""A/B Testing service - split test prompts, compare performance metrics."""

from app.core.db import FirestoreDB, new_id, now_iso

AB_TESTS = "ab_tests"
AB_VARIANTS = "ab_variants"
AB_RESULTS = "ab_results"


# ─── Test Management ─────────────────────────────────

def create_ab_test(
    db: FirestoreDB,
    workspace_id: str,
    name: str,
    description: str | None = None,
    prompt_id: str | None = None,
    variants: list[dict] | None = None,
    traffic_split: int = 50,
) -> dict:
    """Create an A/B test with variants."""
    test = {
        "id": new_id(),
        "workspace_id": workspace_id,
        "name": name,
        "description": description,
        "prompt_id": prompt_id,
        "status": "draft",
        "traffic_split": max(0, min(100, int(traffic_split))),  # % to variant A
        "created_at": now_iso(),
        "updated_at": now_iso(),
        "started_at": None,
        "completed_at": None,
    }
    db.add(AB_TESTS, test)
    
    # Create variants
    if variants:
        for i, v in enumerate(variants):
            variant = {
                "id": new_id(),
                "test_id": test["id"],
                "name": v.get("name", f"Variant {chr(65 + i)}"),
                "content": v.get("content"),
                "is_control": i == 0,
                "created_at": now_iso(),
            }
            db.add(AB_VARIANTS, variant)
    
    return test


def list_ab_tests(db: FirestoreDB, workspace_id: str) -> list[dict]:
    """List all A/B tests for a workspace."""
    rows = db.query(AB_TESTS, "workspace_id", workspace_id)
    rows.sort(key=lambda r: r.get("created_at") or "", reverse=True)
    return rows


def get_ab_test(db: FirestoreDB, test_id: str) -> dict | None:
    """Get an A/B test by ID."""
    return db.get(AB_TESTS, test_id)


def get_running_test_for_prompt(
    db: FirestoreDB, workspace_id: str, prompt_id: str
) -> dict | None:
    """The running A/B test for a prompt in a workspace, if one exists.

    At most one running test per prompt is routed: if two were started
    (e.g. by hand), the most recently started wins and the other keeps
    recording manual results only.
    """
    running = [
        t for t in db.query(AB_TESTS, "workspace_id", workspace_id)
        if t.get("status") == "running" and str(t.get("prompt_id") or "") == str(prompt_id)
    ]
    if not running:
        return None
    running.sort(key=lambda t: t.get("started_at") or "", reverse=True)
    return running[0]


def get_running_test(db: FirestoreDB, test_id: str) -> dict | None:
    """A test by id, only when it is actually running (else None)."""
    test = db.get(AB_TESTS, test_id)
    if test is None or test.get("status") != "running":
        return None
    return test


def resolve_variant(
    db: FirestoreDB,
    prompt_id: str | None,
    test_id: str | None = None,
    run_id: str | None = None,
    workspace_id: str | None = None,
    rng: object = None,
) -> dict | None:
    """One shared variant resolution for the runtime and the gateway.

    Finds the running test (the named test when ``test_id`` is given,
    else the running test for ``prompt_id``) and picks one variant
    per its traffic_split. Returns the variant row, or None when no
    running test matches or the test has no variants.

    ``run_id`` seeds the pick, so every call for the same run resolves
    the same variant: a multi-turn run never flips mid-run, and the
    runtime and the gateway agree for that run without sharing state.
    Without a run id the pick uses the global random, as before.
    ``rng`` is an injectable ``random`` module (tests pass a seeded one).
    """
    import random as _random

    test = None
    if test_id:
        test = get_running_test(db, str(test_id))
    elif prompt_id:
        if workspace_id:
            test = get_running_test_for_prompt(db, str(workspace_id), str(prompt_id))
        else:
            running = [
                t for t in db.query(AB_TESTS, "prompt_id", str(prompt_id))
                if t.get("status") == "running"
            ]
            if running:
                running.sort(key=lambda t: t.get("started_at") or "", reverse=True)
                test = running[0]
    if test is None:
        return None
    if rng is None and run_id is not None:
        rng = _random.Random(str(run_id))
    return pick_variant(db, test, rng=rng)


def pick_variant(db: FirestoreDB, test: dict, rng: object = None) -> dict | None:
    """Pick one variant of a running test, weighted by ``traffic_split``.

    ``traffic_split`` is the percent of traffic for the first variant
    (the control); with two variants the rest goes to the second. With
    more than two, the remainder is split evenly across the rest. A
    split of 100 always picks the control, 0 never does. ``rng`` is an
    injectable ``random`` module (tests pass a seeded one).
    """
    import random as _random

    variants = list_variants(db, test["id"])
    if not variants:
        return None
    if len(variants) == 1:
        return variants[0]
    rng = rng or _random
    split = test.get("traffic_split", 50)
    try:
        split = int(split)
    except (TypeError, ValueError):
        split = 50
    split = max(0, min(100, split))
    roll = rng.random() * 100
    if roll < split:
        return variants[0]
    rest = variants[1:]
    if len(rest) == 1:
        return rest[0]
    idx = min(len(rest) - 1, int((roll - split) / (100 - split) * len(rest))) if split < 100 else 0
    return rest[idx]


def start_ab_test(db: FirestoreDB, test_id: str) -> dict:
    """Start an A/B test."""
    test = db.get(AB_TESTS, test_id)
    if not test:
        from app.services.workspace_service import WorkspaceNotFoundError
        raise WorkspaceNotFoundError()
    test["status"] = "running"
    test["started_at"] = now_iso()
    test["updated_at"] = now_iso()
    db.set(AB_TESTS, test_id, test)
    return test


def stop_ab_test(db: FirestoreDB, test_id: str) -> dict:
    """Stop an A/B test."""
    test = db.get(AB_TESTS, test_id)
    if not test:
        from app.services.workspace_service import WorkspaceNotFoundError
        raise WorkspaceNotFoundError()
    test["status"] = "completed"
    test["completed_at"] = now_iso()
    test["updated_at"] = now_iso()
    db.set(AB_TESTS, test_id, test)
    return test


# ─── Variants ────────────────────────────────────────

def list_variants(db: FirestoreDB, test_id: str) -> list[dict]:
    """List all variants for an A/B test."""
    rows = db.query(AB_VARIANTS, "test_id", test_id)
    return rows


def get_variant(db: FirestoreDB, variant_id: str) -> dict | None:
    """Get a variant by ID."""
    return db.get(AB_VARIANTS, variant_id)


def update_variant(db: FirestoreDB, variant_id: str, updates: dict) -> dict:
    """Update a variant."""
    variant = db.get(AB_VARIANTS, variant_id)
    if not variant:
        from app.services.workspace_service import WorkspaceNotFoundError
        raise WorkspaceNotFoundError()
    variant.update(updates)
    db.set(AB_VARIANTS, variant_id, variant)
    return variant


# ─── Results ─────────────────────────────────────────

def record_ab_result(
    db: FirestoreDB,
    test_id: str,
    variant_id: str,
    input_text: str,
    output_text: str,
    score: float | None = None,
    latency_ms: int | None = None,
    tokens_used: int | None = None,
    user_feedback: str | None = None,
) -> dict:
    """Record a result for an A/B test variant."""
    result = {
        "id": new_id(),
        "test_id": test_id,
        "variant_id": variant_id,
        "input": input_text,
        "output": output_text,
        "score": score,
        "latency_ms": latency_ms,
        "tokens_used": tokens_used,
        "user_feedback": user_feedback,
        "created_at": now_iso(),
    }
    db.add(AB_RESULTS, result)
    return result


def get_test_results(db: FirestoreDB, test_id: str) -> dict:
    """Get aggregated results for all variants in a test."""
    variants = list_variants(db, test_id)
    
    results_by_variant = {}
    for variant in variants:
        results = db.query(AB_RESULTS, "variant_id", variant["id"])
        scores = [r.get("score") for r in results if r.get("score") is not None]
        latencies = [r.get("latency_ms") for r in results if r.get("latency_ms") is not None]
        tokens = [r.get("tokens_used") for r in results if r.get("tokens_used") is not None]
        
        results_by_variant[variant["id"]] = {
            "variant": variant,
            "total_runs": len(results),
            "avg_score": round(sum(scores) / len(scores), 3) if scores else None,
            "min_score": min(scores) if scores else None,
            "max_score": max(scores) if scores else None,
            "avg_latency_ms": round(sum(latencies) / len(latencies)) if latencies else None,
            "avg_tokens": round(sum(tokens) / len(tokens)) if tokens else None,
            "positive_feedback": sum(1 for r in results if r.get("user_feedback") == "positive"),
            "negative_feedback": sum(1 for r in results if r.get("user_feedback") == "negative"),
        }
    
    # Determine winner
    variant_results = list(results_by_variant.values())
    if len(variant_results) >= 2:
        variant_results.sort(key=lambda v: v.get("avg_score") or 0, reverse=True)
        winner = variant_results[0]
        if winner.get("avg_score") and winner["total_runs"] >= 10:
            results_by_variant["winner"] = winner["variant"]["id"]
    
    return {
        "test_id": test_id,
        "variants": results_by_variant,
        "winner": results_by_variant.get("winner"),
    }
