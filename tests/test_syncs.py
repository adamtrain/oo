from oo.tui.syncs import GITHUB, ONA, ZIPPY, Syncs


def said(syncs: Syncs, now: float) -> list[str]:
    return [text.plain for text in syncs.said(now)]


def test_only_a_sync_thats_behind_says_anything_and_it_counts_from_when_it_last_worked():
    syncs = Syncs(opened=0.0)
    syncs.ok(ONA, 5.0)
    syncs.ok(GITHUB, 10.0)
    assert said(syncs, 20.0) == []
    syncs.missed(GITHUB)
    assert said(syncs, 20.0) == ["GitHub synced 10s ago"]
    assert said(syncs, 135.0) == ["GitHub synced 2m 05s ago"]  # and counts up
    # Missed again, it still counts from when it last worked.
    syncs.missed(GITHUB)
    assert said(syncs, 135.0) == ["GitHub synced 2m 05s ago"]
    # Each that's behind says so, in the order they fell behind.
    syncs.missed(ONA)
    assert said(syncs, 135.0) == ["GitHub synced 2m 05s ago", "Ona synced 2m 10s ago"]
    syncs.ok(GITHUB, 140.0)
    assert said(syncs, 141.0) == ["Ona synced 2m 16s ago"]


def test_one_that_has_never_worked_counts_from_when_oo_opened():
    syncs = Syncs(opened=100.0)
    syncs.missed(ZIPPY)
    assert said(syncs, 130.0) == ["Zippy not synced in 30s"]
    syncs.ok(ZIPPY, 131.0)
    assert said(syncs, 140.0) == []
