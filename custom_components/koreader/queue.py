"""Commands waiting for a reader's next check-in."""

from __future__ import annotations

from datetime import datetime, timedelta

from homeassistant.util import dt as dt_util
from pykoreader import commands as kcmd

# One-shot commands act on what the reader shows at the moment they are pressed.
# A reader that checks in later than this doesn't get them: Suspend pressed at night
# must not put the reader back to sleep in the morning, and a page number from
# yesterday may land in another book. Settings (frontlight, dark mode, WiFi),
# messages, refresh and sync wait as long as it takes.
# The age must stay well above the plugin's check-in interval (5 minutes by default),
# or an awake reader would miss them.
ONE_SHOT_MAX_AGE = timedelta(minutes=15)
ONE_SHOT_TYPES = frozenset(
    {
        kcmd.PAGE_TURN,
        kcmd.GOTO_CHAPTER,
        kcmd.GOTO_PAGE,
        kcmd.TOGGLE_BOOKMARK,
        kcmd.SUSPEND,
        kcmd.RESTART,
    }
)


class CommandQueue:
    """pykoreader's queue (latest setting wins, capped), plus when each was queued.

    The queue time stays in here: the reader and ``pending`` see the commands only.
    """

    def __init__(self) -> None:
        self._items: list[tuple[datetime, kcmd.Command]] = []

    def add(self, command: kcmd.Command) -> None:
        command_type = command.get("type")
        if command_type is None:
            raise ValueError("command must have a 'type' key")
        if command_type in kcmd.COALESCE_TYPES:
            self._items = [
                item for item in self._items if item[1].get("type") != command_type
            ]
        self._items.append((dt_util.utcnow(), command))
        self._items = self._items[-kcmd.MAX_QUEUED_COMMANDS :]

    def _fresh(self) -> list[tuple[datetime, kcmd.Command]]:
        oldest = dt_util.utcnow() - ONE_SHOT_MAX_AGE
        return [
            (queued_at, command)
            for queued_at, command in self._items
            if command.get("type") not in ONE_SHOT_TYPES or queued_at >= oldest
        ]

    def drain(self) -> list[kcmd.Command]:
        """Return what the reader should get now and clear the queue."""
        commands = self.pending
        self._items = []
        return commands

    @property
    def pending(self) -> list[kcmd.Command]:
        """The commands a check-in right now would get."""
        return [command for _, command in self._fresh()]

    def __len__(self) -> int:
        return len(self._fresh())
