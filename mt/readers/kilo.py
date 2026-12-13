"""Kilo Code CLI (npm @kilocode/cli, binary `kilo`): an opencode fork, same store under a `kilo` directory.

Verified against Kilo-Org/kilocode tag v7.8.40 (= npm @kilocode/cli 7.8.40, Dec 2026):
- packages/core/src/global.ts: `app = "kilo"`, data dir = `xdg-basedir` data home + "/kilo", i.e.
  `$XDG_DATA_HOME/kilo` or `~/.local/share/kilo` on Linux, macOS and Windows alike (xdg-basedir falls
  back to `<home>/.local/share` everywhere; on Windows that is `%USERPROFILE%\\.local\\share\\kilo`).
- packages/opencode/src/storage/db.ts `getChannelPath`: `kilo.db` for the latest/beta/prod channels,
  else `kilo-<channel>.db`, falling back to a pre-rename `opencode-<channel>.db` in the same directory.
  (`KILO_DB` may point elsewhere; not followed.)
- packages/core/src/database/migration/*.ts (44 migrations): the opencode tables (message, part,
  session_message, session_part, session_input, todo, ...) plus Kilo's own `kilo_board`
  (objective = excerpt of the user's first prompt), `kilo_board_message` (body = text one agent session
  posts to another), `kilo_continuation_intent` (cloud hand-off metadata). Secrets sit in `account`
  (access/refresh tokens), `control_account` and `credential`, all skipped by the opencode reader.
- packages/opencode/src/storage/storage.ts: `<data>/storage/**.json` keeps the opencode JSON layout.
So `KiloReader` subclasses `OpencodeReader`: other name, data dir and db glob, two more tables tagged.

`KiloCliLegacyReader` covers the pre-rewrite CLI (npm @kilocode/cli 0.x, Oct 2025 - Jan 2026, checked in
0.26.1 index.js `KiloCodePaths`): Roo-style tasks in `<home>/.kilocode/cli/global/tasks/<id>/`
(`HOME` or `USERPROFILE`, so the same place on every OS), read with the Cline/Roo task reader.
"""
import glob
import os
from typing import Iterator, Tuple

from .base import Source
from .cline import _TaskReader
from .opencode import OpencodeReader, _walk


class KiloReader(OpencodeReader):
    name = "kilo"

    def data_dir(self) -> str:
        xdg = os.environ.get("XDG_DATA_HOME")
        # Honour XDG only for the real user's home, so a fixture home never reads the machine's store.
        if xdg and os.path.isabs(xdg) and os.path.realpath(self.home) == os.path.realpath(os.path.expanduser("~")):
            return os.path.join(xdg, "kilo")
        return os.path.join(self.home, ".local", "share", "kilo")

    def sources(self) -> Iterator[Source]:
        d = self.data_dir()
        if not os.path.isdir(d):
            return
        for p in sorted(glob.glob(os.path.join(d, "kilo*.db"))):
            if os.path.isfile(p):
                yield Source(self.name, os.path.basename(p), p)
        yield from super().sources()   # legacy opencode-<channel>.db, then storage/

    def _row_texts(self, rec: dict) -> Iterator[Tuple[str, str]]:
        t = rec["table"]
        if t not in ("kilo_board", "kilo_board_message"):
            yield from super()._row_texts(rec)
            return
        yield "other", "table"
        yield "other", t
        yield "other", "row"
        if "role" in rec:
            yield "other", "role"
            yield from _walk(rec["role"], "other")
        for k, x in rec["row"].items():
            yield "other", k
            if t == "kilo_board" and k == "objective":
                yield from _walk(x, "human")
            elif t == "kilo_board_message" and k == "body":
                yield from _walk(x, "assistant")
            else:
                yield from _walk(x, "other")


class KiloCliLegacyReader(_TaskReader):
    """@kilocode/cli 0.x: the VS Code extension core run headless, tasks under ~/.kilocode/cli/global."""
    name = "kilo-cli-legacy"

    def sources(self) -> Iterator[Source]:
        root = os.path.join(self.home, ".kilocode", "cli", "global")
        try:
            if os.path.isdir(root):
                yield from self._tasks("kilocode-cli", root)
        except OSError:
            return


READERS = [KiloReader, KiloCliLegacyReader]
