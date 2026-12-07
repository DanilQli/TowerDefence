"""Experimental server-side clan economy, SQLite only.

NOT connected to public routes. Accounts must be provisioned by a trusted
migration process; never accept these values from clients. Every operation and
its replay marker commit in a single SQLite transaction.
"""
from __future__ import annotations
import contextlib
import hashlib
import json
import re
import sqlite3
import time
from typing import Any, Iterator

_OPERATION_ID = re.compile(r"^[A-Za-z0-9_-]{16,80}$")

class EconomyError(Exception):
    pass

class ClanEconomy:
    def __init__(self, db_path: str, creation_cost: int = 100):
        if creation_cost < 0:
            raise ValueError("negative_cost")
        self.db_path = db_path
        self.creation_cost = creation_cost
        with self._transaction() as c:
            c.execute("CREATE TABLE IF NOT EXISTS economy_accounts (uid TEXT PRIMARY KEY, diamonds INTEGER NOT NULL CHECK(diamonds >= 0), campaign5 INTEGER NOT NULL CHECK(campaign5 IN (0,1)))")
            c.execute("CREATE TABLE IF NOT EXISTS economy_cards (uid TEXT NOT NULL, card_id TEXT NOT NULL, amount INTEGER NOT NULL CHECK(amount >= 0), PRIMARY KEY(uid,card_id), FOREIGN KEY(uid) REFERENCES economy_accounts(uid))")
            c.execute("CREATE TABLE IF NOT EXISTS economy_operations (uid TEXT NOT NULL, op_id TEXT NOT NULL, fingerprint TEXT NOT NULL, response TEXT NOT NULL, PRIMARY KEY(uid,op_id))")

    @contextlib.contextmanager
    def _transaction(self) -> Iterator[sqlite3.Connection]:
        c = sqlite3.connect(self.db_path, timeout=20, isolation_level=None)
        c.execute("PRAGMA foreign_keys=ON")
        try:
            c.execute("BEGIN IMMEDIATE")
            yield c
            c.commit()
        except BaseException:
            c.rollback()
            raise
        finally:
            c.close()

    def provision_trusted(self, uid: str, diamonds: int, campaign5: bool, cards: dict[str, int]) -> None:
        """One-time administrative migration. Must NEVER be exposed as client API."""
        if not uid or diamonds < 0 or any(not k or int(v) < 0 for k, v in cards.items()):
            raise EconomyError("invalid_account")
        with self._transaction() as c:
            if c.execute("SELECT 1 FROM economy_accounts WHERE uid=?", (uid,)).fetchone():
                raise EconomyError("already_provisioned")
            c.execute("INSERT INTO economy_accounts VALUES (?,?,?)", (uid, diamonds, int(campaign5)))
            c.executemany("INSERT INTO economy_cards VALUES (?,?,?)", [(uid, k, int(v)) for k, v in cards.items()])

    def register_new_account(self, uid: str) -> dict[str, Any]:
        """Create a fresh server account with no client-supplied assets.

        Call only after the UID has been verified by the authentication layer.
        Existing accounts are never overwritten. Does not migrate old saves.
        """
        if not uid or len(uid) > 128:
            raise EconomyError("invalid_account")
        with self._transaction() as c:
            c.execute("INSERT INTO economy_accounts(uid,diamonds,campaign5) VALUES (?,0,0) ON CONFLICT(uid) DO NOTHING", (uid,))
            return self._snapshot(c, uid)

    @staticmethod
    def _snapshot(c: sqlite3.Connection, uid: str) -> dict[str, Any]:
        row = c.execute("SELECT diamonds,campaign5 FROM economy_accounts WHERE uid=?", (uid,)).fetchone()
        if not row:
            raise EconomyError("account_not_migrated")
        cards = {str(k): int(v) for k, v in c.execute("SELECT card_id,amount FROM economy_cards WHERE uid=?", (uid,))}
        return {"diamonds": int(row[0]), "campaign5": bool(row[1]), "cards": cards}

    def snapshot(self, uid: str) -> dict[str, Any]:
        """Return server balances; callers must derive uid from verified auth."""
        with self._transaction() as c:
            return self._snapshot(c, uid)

    def apply_verified_reward(self, uid: str, event_id: str, diamonds: int = 0,
                              cards: dict[str, int] | None = None, campaign5: bool = False) -> dict[str, Any]:
        """INTERNAL ONLY. Called after server verifies the actual reward event.

        This method does not verify games or rewards; never expose it to clients.
        Event identity and reward parameters are persisted atomically with credit.
        """
        cards = dict(cards or {})
        if type(diamonds) is not int or diamonds < 0 or diamonds > 1000000:
            raise EconomyError("invalid_reward")
        for key, amount in cards.items():
            if not isinstance(key, str) or not re.fullmatch(r"Turret_[0-9]{1,3}T1", key) or type(amount) is not int or not 0 <= amount <= 1000000:
                raise EconomyError("invalid_reward")
        if type(campaign5) is not bool:
            raise EconomyError("invalid_reward")
        payload = {"action": "verified_reward", "diamonds": diamonds, "cards": cards, "campaign5": campaign5}
        with self._transaction() as c:
            fingerprint, replay = self._replay(c, uid, event_id, payload)
            if replay is not None:
                return replay
            self._snapshot(c, uid)
            c.execute("UPDATE economy_accounts SET diamonds=diamonds+?,campaign5=MAX(campaign5,?) WHERE uid=?", (diamonds, int(campaign5), uid))
            for card_id, amount in cards.items():
                c.execute("INSERT INTO economy_cards(uid,card_id,amount) VALUES (?,?,?) ON CONFLICT(uid,card_id) DO UPDATE SET amount=amount+excluded.amount", (uid, card_id, amount))
            return self._store(c, uid, event_id, fingerprint, self._snapshot(c, uid))

    @staticmethod
    def _replay(c: sqlite3.Connection, uid: str, op_id: str, payload: dict[str, Any]) -> tuple[str, dict[str, Any] | None]:
        if not uid or not _OPERATION_ID.fullmatch(op_id):
            raise EconomyError("invalid_operation")
        fingerprint = hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
        prior = c.execute("SELECT fingerprint,response FROM economy_operations WHERE uid=? AND op_id=?", (uid, op_id)).fetchone()
        if prior:
            if prior[0] != fingerprint:
                raise EconomyError("operation_conflict")
            return fingerprint, json.loads(prior[1])
        return fingerprint, None

    @staticmethod
    def _store(c: sqlite3.Connection, uid: str, op_id: str, fingerprint: str, result: dict[str, Any]) -> dict[str, Any]:
        c.execute("INSERT INTO economy_operations VALUES (?,?,?,?)", (uid, op_id, fingerprint, json.dumps(result)))
        return result

    def create_clan(self, uid: str, nick: str, name: str, op_id: str) -> dict[str, Any]:
        name, nick = str(name).strip(), str(nick).strip()[:32] or 'Player'
        if not 3 <= len(name) <= 24:
            raise EconomyError("invalid_name")
        payload = {"action": "create", "name": name, "nick": nick}
        with self._transaction() as c:
            fingerprint, replay = self._replay(c, uid, op_id, payload)
            if replay is not None:
                return replay
            account = c.execute("SELECT diamonds,campaign5 FROM economy_accounts WHERE uid=?", (uid,)).fetchone()
            if not account:
                raise EconomyError("account_not_migrated")
            if not account[1]:
                raise EconomyError("campaign_required")
            if account[0] < self.creation_cost:
                raise EconomyError("insufficient_diamonds")
            if c.execute("SELECT 1 FROM clan_members WHERE uid=?", (uid,)).fetchone():
                raise EconomyError("already_in_clan")
            if c.execute("SELECT 1 FROM clans WHERE LOWER(name)=LOWER(?)", (name,)).fetchone():
                raise EconomyError("name_taken")
            now = int(time.time())
            cur = c.execute("INSERT INTO clans(name,owner_uid,created_at) VALUES (?,?,?)", (name, uid, now))
            cid = int(cur.lastrowid)
            c.execute("INSERT INTO clan_members(clan_id,uid,nick,role,joined_at) VALUES (?,?,?,'owner',?)", (cid, uid, nick, now))
            c.execute("UPDATE economy_accounts SET diamonds=diamonds-? WHERE uid=?", (self.creation_cost, uid))
            return self._store(c, uid, op_id, fingerprint, {"ok": True, "clan_id": cid, "diamonds": int(account[0])-self.creation_cost})

    def donate(self, uid: str, request_id: int, op_id: str) -> dict[str, Any]:
        payload = {"action": "donate", "request_id": request_id}
        with self._transaction() as c:
            fingerprint, replay = self._replay(c, uid, op_id, payload)
            if replay is not None:
                return replay
            member = c.execute("SELECT clan_id FROM clan_members WHERE uid=?", (uid,)).fetchone()
            request = c.execute("SELECT clan_id,uid,card_id,amount_got,amount_max FROM clan_card_requests WHERE id=?", (request_id,)).fetchone()
            if not member or not request or member[0] != request[0]:
                raise EconomyError("not_found")
            target, card_id = str(request[1]), str(request[2])
            if target == uid:
                raise EconomyError("self_donate")
            if request[3] >= request[4]:
                raise EconomyError("full")
            target_member = c.execute("SELECT 1 FROM clan_members WHERE uid=? AND clan_id=?", (target, member[0])).fetchone()
            if not target_member:
                raise EconomyError("recipient_not_in_clan")
            if not c.execute("SELECT 1 FROM economy_accounts WHERE uid=?", (target,)).fetchone():
                raise EconomyError("account_not_migrated")
            available = c.execute("SELECT amount FROM economy_cards WHERE uid=? AND card_id=?", (uid, card_id)).fetchone()
            if not available or available[0] < 1:
                raise EconomyError("insufficient_cards")
            c.execute("UPDATE economy_cards SET amount=amount-1 WHERE uid=? AND card_id=?", (uid,card_id))
            c.execute("INSERT INTO economy_cards(uid,card_id,amount) VALUES (?,?,1) ON CONFLICT(uid,card_id) DO UPDATE SET amount=amount+1", (target,card_id))
            c.execute("UPDATE clan_card_requests SET amount_got=amount_got+1 WHERE id=?", (request_id,))
            return self._store(c, uid, op_id, fingerprint, {"ok": True, "card_id": card_id, "remaining": int(available[0])-1})
