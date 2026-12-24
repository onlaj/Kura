"""
Cost of deleting one item from a large album: today's full replay vs the
Bradley-Terry approach proposed in docs/noisy_voters_and_cycles.md.

Uses the real Database class on an on-disk SQLite file. Media rows and votes
are inserted directly (no media files needed). Each measurement starts from a
fresh copy of the database because deletion is destructive.

Run from the repo root:  python tests/benchmark_delete_cost.py
"""
from __future__ import annotations

import os
import shutil
import sys
import tempfile
import time

import numpy as np

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
sys.path.insert(0, os.path.abspath(os.path.dirname(__file__)))

from benchmark_fix_costs import aggregate, bt_newman, make_votes  # noqa: E402
from db.database import Database  # noqa: E402


def build(path, albums):
    """albums: list of (name, rating_system, n_items, n_votes). Returns {name: (album_id, ids)}."""
    db = Database(path)
    out = {}
    for name, system, n, v in albums:
        album_id = db.create_album(name, system)
        db.cursor.executemany(
            "INSERT INTO media (path, type, album_id) VALUES (?, 'image', ?)",
            [(f"/x/{name}/{i}.jpg", album_id) for i in range(n)])
        ids = [r[0] for r in db.cursor.execute(
            "SELECT id FROM media WHERE album_id = ? ORDER BY id", (album_id,))]
        w, l = make_votes(n, v, "local", seed=len(out))
        db.cursor.executemany(
            "INSERT INTO votes (winner_id, loser_id, album_id) VALUES (?, ?, ?)",
            [(ids[a], ids[b], album_id) for a, b in zip(w.tolist(), l.tolist())])
        db.cursor.execute("UPDATE albums SET total_media = ? WHERE id = ?", (n, album_id))
        db.conn.commit()
        out[name] = (album_id, ids)
    # Bring ratings to a realistic state before measuring
    db._recalculate_ratings()
    db.close()
    return out


def time_today(template, victim_id):
    path = template + ".run"
    shutil.copy(template, path)
    db = Database(path)
    t = time.perf_counter()
    db.delete_media(victim_id, recalculate=True)
    dt = time.perf_counter() - t
    db.close()
    os.remove(path)
    return dt


def time_bt(template, album_id, victim_id):
    """
    Proposed path: delete the item and its votes, decrement the vote counts of
    its former opponents, warm re-fit BT on the album's remaining votes, and
    write the scores back. Elo/Glicko ratings are not replayed (they only steer
    pairing once BT drives the displayed ranking).
    """
    path = template + ".run"
    shutil.copy(template, path)
    db = Database(path)
    c = db.cursor
    # State the app would already hold in memory before the delete
    rows = np.array(c.execute("SELECT winner_id, loser_id, weight FROM votes WHERE album_id = ?",
                              (album_id,)).fetchall(), dtype=np.int64)
    ids = np.array([r[0] for r in c.execute("SELECT id FROM media WHERE album_id = ? ORDER BY id",
                                            (album_id,))])
    index = {mid: k for k, mid in enumerate(ids)}
    w = np.array([index[x] for x in rows[:, 0]])
    l = np.array([index[x] for x in rows[:, 1]])
    beta, _ = bt_newman(*aggregate(w, l, len(ids)), len(ids))

    t = time.perf_counter()
    db.conn.execute("BEGIN")
    opponents = c.execute(
        "SELECT CASE WHEN winner_id = ? THEN loser_id ELSE winner_id END, COUNT(*) "
        "FROM votes WHERE winner_id = ? OR loser_id = ? GROUP BY 1",
        (victim_id, victim_id, victim_id)).fetchall()
    c.execute("DELETE FROM votes WHERE winner_id = ? OR loser_id = ?", (victim_id, victim_id))
    c.execute("DELETE FROM media WHERE id = ?", (victim_id,))
    c.executemany("UPDATE media SET votes = votes - ? WHERE id = ?",
                  [(cnt, mid) for mid, cnt in opponents])
    c.execute("UPDATE albums SET total_media = total_media - 1 WHERE id = ?", (album_id,))
    t_sql = time.perf_counter() - t

    t1 = time.perf_counter()
    k = index[victim_id]
    keep = (w != k) & (l != k)
    remap = np.arange(len(ids))
    remap[k + 1:] -= 1
    w2, l2 = remap[w[keep]], remap[l[keep]]
    p0 = np.exp(np.delete(beta, k))
    beta2, iters = bt_newman(*aggregate(w2, l2, len(ids) - 1), len(ids) - 1, p0=p0)
    t_fit = time.perf_counter() - t1

    t2 = time.perf_counter()
    new_ids = np.delete(ids, k)
    # bt_score column does not exist yet; write into rating to measure the same I/O
    c.executemany("UPDATE media SET rating = ? WHERE id = ?",
                  zip(beta2.tolist(), new_ids.tolist()))
    db.conn.commit()
    t_write = time.perf_counter() - t2
    db.close()
    os.remove(path)
    return t_sql, t_fit, iters, t_write


def main():
    cases = [
        ("Glicko, 1,000 items / 30,000 votes", [("A", "glicko2", 1000, 30_000)], "A"),
        ("Elo, 1,000 items / 30,000 votes", [("A", "elo", 1000, 30_000)], "A"),
        ("Glicko, 5,000 items / 50,000 votes", [("A", "glicko2", 5000, 50_000)], "A"),
        ("Glicko, 5,000 items / 150,000 votes", [("A", "glicko2", 5000, 150_000)], "A"),
        ("Elo, 5,000 items / 150,000 votes", [("A", "elo", 5000, 150_000)], "A"),
        ("Small album (100 items / 1,000 votes) next to a 5,000 / 150,000 Glicko album",
         [("Big", "glicko2", 5000, 150_000), ("Small", "glicko2", 100, 1_000)], "Small"),
    ]
    tmp = tempfile.mkdtemp()
    print("| Case | Today: delete_media (full replay) | Proposed: SQL delete + counts | BT warm re-fit | Write scores | Proposed total |")
    print("|---|---|---|---|---|---|")
    for label, albums, target in cases:
        template = os.path.join(tmp, "t.db")
        if os.path.exists(template):
            os.remove(template)
        info = build(template, albums)
        album_id, ids = info[target]
        victim = ids[len(ids) // 2]  # a mid-ranked item with a typical number of votes
        today = time_today(template, victim)
        t_sql, t_fit, iters, t_write = time_bt(template, album_id, victim)
        total = t_sql + t_fit + t_write
        print(f"| {label} | {today:.2f} s | {t_sql * 1000:.0f} ms | {t_fit * 1000:.0f} ms ({iters} it) | "
              f"{t_write * 1000:.0f} ms | {total * 1000:.0f} ms |")
    shutil.rmtree(tmp)


if __name__ == "__main__":
    main()
