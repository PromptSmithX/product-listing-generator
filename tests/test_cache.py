import json
from uuid import uuid4

import pytest

from app.db import tx_immediate
from app.services import cache
from tests.test_queue import engine


def key(**changes):
    inputs = dict(image_hashes=["a", "b"], facts={"name":"Việt Nam", "nested":{"b":2,"a":1}}, profile_id="general-en", profile_version=1,
                  language="en-US", prompt_hash="composed_hash", model="gemini-3.1-flash-lite", mode="generate_all")
    return cache.make_cache_key(**{**inputs, **changes})


def test_canonical_all_inputs_and_order():
    assert key() == key(facts={"nested":{"a":1,"b":2},"name":"Việt Nam"})
    changes = [dict(image_hashes=["b","a"]),dict(facts={}),dict(profile_id="other"),dict(profile_version=2),dict(language="vi-VN"),
               dict(prompt_hash="new"),dict(model="other"),dict(mode="refresh_from_title"),dict(approved_title="title"),dict(preprocess_version="2")]
    assert all(key() != key(**change) for change in changes)


def test_only_approved_current_same_owner_cache_hit_no_attempt(engine, create_user):
    product = engine.make_product()
    job = engine.enqueue(product)
    engine.worker().run_once()
    revision_id = engine.row("products", product)["current_revision_id"]
    cache_key = job["cache_key"]
    assert cache.lookup(cache_key, owner_id=engine.actor["id"], settings=engine.cfg) is None
    with tx_immediate(settings=engine.cfg) as conn:
        conn.execute("UPDATE listing_revisions SET approval_state='approved' WHERE id=?", (revision_id,))
    assert cache.lookup(cache_key, owner_id=engine.actor["id"], settings=engine.cfg)["id"] == revision_id
    foreign = create_user(username="cache-other")
    assert cache.lookup(cache_key, owner_id=foreign["id"], settings=engine.cfg) is None
    target = engine.make_product()
    cached = engine.enqueue(target)
    assert cached["state"] == "succeeded" and cached["attempts"] == 0
    revision = engine.row("listing_revisions", engine.row("products", target)["current_revision_id"])
    assert revision["source"] == "cache" and revision["approval_state"] == "draft"
    assert engine.scalar("SELECT COUNT(*) FROM api_attempts") == 1
    forced = engine.enqueue(engine.make_product(), force=True)
    assert forced["state"] == "queued" and forced["attempts"] == 0


@pytest.mark.parametrize("column,value", [("stale",1),("needs_review",1),("errors_json",'["bad"]'),("approval_state","rejected")])
def test_invalid_current_not_cacheable(engine,column,value):
    product = engine.make_product()
    job = engine.enqueue(product)
    engine.worker().run_once()
    current = engine.row("products",product)["current_revision_id"]
    with tx_immediate(settings=engine.cfg) as conn:
        conn.execute("UPDATE listing_revisions SET approval_state='approved' WHERE id=?",(current,))
        conn.execute(f"UPDATE listing_revisions SET {column}=? WHERE id=?",(value,current))
    assert cache.lookup(job["cache_key"],owner_id=engine.actor["id"],settings=engine.cfg) is None


def test_old_approved_revision_not_cacheable(engine):
    product=engine.make_product()
    job=engine.enqueue(product)
    engine.worker().run_once()
    with tx_immediate(settings=engine.cfg) as conn:
        conn.execute("UPDATE listing_revisions SET approval_state='approved' WHERE product_id=?",(product,))
        conn.execute("UPDATE products SET current_revision_id=NULL WHERE id=?",(product,))
    assert cache.lookup(job["cache_key"],owner_id=engine.actor["id"],settings=engine.cfg) is None
