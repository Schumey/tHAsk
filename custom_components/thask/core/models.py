"""Data model for task lists and tasks."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone, tzinfo
from typing import Any
from uuid import uuid4

from .period import Granularity, Period


# The next found period of a custom period rule: (rule id, start after this day, today) -> period or None.
type CustomResolver = Callable[[str, date, date], Period | None]


def new_id() -> str:
    return uuid4().hex


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass(slots=True)
class Recurrence:
    """Repeat every `interval` units. The next due period keeps the task's granularity.

    Weekly recurrences of a day can name several weekdays (0 = Monday): "every Wednesday and Saturday",
    with an interval "every other week on Monday and Thursday". The unit "custom" repeats in the next
    period its rule finds ("every X block"); `interval` is then ignored.

    A weekly recurrence of a week ("week 46") can be due `times` times in it: the task stays due in that week
    until it was completed `times` times (`done` counts them), then the next week starts over.
    """

    unit: Granularity
    interval: int = 1
    weekdays: tuple[int, ...] = ()
    times: int = 1
    done: int = 0

    def __post_init__(self) -> None:
        self.weekdays = tuple(sorted({int(day) for day in self.weekdays if 0 <= int(day) <= 6}))
        self.times = max(1, int(self.times))
        self.done = max(0, int(self.done))

    def repeats_in_period(self, period: Period) -> bool:
        """Whether completing the task once more leaves it due in the same period (more `times` to go)."""
        return self.unit is Granularity.WEEK and period.granularity is Granularity.WEEK and self.done + 1 < self.times

    def next_period(
        self, period: Period, today: date, resolve: CustomResolver | None = None, advance: bool = False
    ) -> Period:
        """The next period after `period` that has not already ended before today.

        A week with `times` left stays the same period, unless `advance` asks for the one after it.
        """
        if not advance and self.repeats_in_period(period) and period.end >= today:
            return period
        if self.unit is Granularity.CUSTOM:
            if period.rule and resolve and (found := resolve(period.rule, period.start, today)):
                return found
            # The rule found nothing (yet): keep the task due, right after the current period with its length.
            following = period.shift(1)
            while following.end < today:
                following = following.shift(1)
            return following
        if self.weekdays and self.unit is Granularity.WEEK and period.granularity is Granularity.DAY:
            return Period.day(self._next_weekday(period.start, today))
        following = period.shift(self.interval, self.unit)
        while following.end < today:
            following = following.shift(self.interval, self.unit)
        return following

    def _next_weekday(self, day: date, today: date) -> date:
        # Weeks are counted from the week of the current due day, so "every other week" stays in step.
        anchor = day - timedelta(days=day.weekday())
        while True:
            day += timedelta(days=1)
            weeks = (day - anchor).days // 7
            if weeks % self.interval == 0 and day.weekday() in self.weekdays and day >= today:
                return day

    def first_day(self, today: date) -> date:
        """The first of the weekdays from today on, for a new task without a due date."""
        return next(today + timedelta(days=offset) for offset in range(7) if (today.weekday() + offset) % 7 in self.weekdays)

    def copy(self) -> Recurrence:
        return Recurrence(self.unit, self.interval, self.weekdays, self.times, self.done)

    def as_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {"unit": self.unit.value, "interval": self.interval}
        if self.weekdays:
            data["weekdays"] = list(self.weekdays)
        if self.times > 1:
            data["times"] = self.times
            data["done"] = self.done
        return data

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Recurrence:
        unit = Granularity(data["unit"])
        weekdays = tuple(data.get("weekdays") or ()) if unit is Granularity.WEEK else ()
        weekly = unit is Granularity.WEEK
        return cls(unit, int(data.get("interval", 1)), weekdays, int(data.get("times", 1)) if weekly else 1,
                   int(data.get("done", 0)) if weekly else 0)


@dataclass(slots=True)
class Step:
    id: str
    title: str
    completed: bool = False

    def as_dict(self) -> dict[str, Any]:
        return {"id": self.id, "title": self.title, "completed": self.completed}

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Step:
        return cls(data.get("id") or new_id(), data["title"], bool(data.get("completed", False)))


@dataclass(slots=True)
class Attachment:
    """A file attached to a task. The file itself lies in `thask_attachments/<task id>/<id>`."""

    id: str
    name: str
    size: int
    content_type: str = "application/octet-stream"
    created: str = field(default_factory=utc_now_iso)

    def as_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "size": self.size,
            "content_type": self.content_type,
            "created": self.created,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Attachment:
        return cls(
            id=data["id"],
            name=data["name"],
            size=int(data.get("size", 0)),
            content_type=data.get("content_type") or "application/octet-stream",
            created=data.get("created") or utc_now_iso(),
        )


TASK_SORTS = ("manual", "priority", "due", "title", "created")
# Priority levels: 0 none, 1 low (green), 2 medium (orange), 3 high (red).
PRIORITIES = (0, 1, 2, 3)
PRIORITY_MEDIUM = 2
PRIORITY_HIGH = 3


def normalize_sort(mode: str) -> str:
    """Older clients and stored lists use "important" for what is now the priority sort."""
    return "priority" if mode == "important" else mode


def sort_tasks(tasks: list[Task], mode: str) -> list[Task]:
    """Order tasks by a list's sort mode; ties keep the manual order."""
    manual = sorted(tasks, key=lambda task: (task.position, task.created))
    match mode:
        case "priority":
            return sorted(manual, key=lambda task: -task.priority)
        case "due":
            return sorted(manual, key=lambda task: task.due.end if task.due else date.max)
        case "title":
            return sorted(manual, key=lambda task: task.title.casefold())
        case "created":
            return sorted(manual, key=lambda task: task.created, reverse=True)
    return manual


@dataclass(slots=True)
class TaskList:
    id: str
    name: str
    group: str | None = None
    color: str | None = None
    icon: str | None = None
    position: float = 0
    # How the list's tasks are ordered: manual (by position) or one of TASK_SORTS.
    sort: str = "manual"
    # Id in the system the list was imported from.
    external_id: str | None = None
    # HA user ids the list is for; empty = everyone. Only for the overview, not access control: the others
    # can still show it (and Home Assistant's todo entities are not per user anyway).
    members: list[str] = field(default_factory=list)
    created: str = field(default_factory=utc_now_iso)
    modified: str = field(default_factory=utc_now_iso)

    EDITABLE = ("name", "group", "color", "icon", "position", "sort", "members")

    def apply(self, patch: dict[str, Any]) -> None:
        for key in self.EDITABLE:
            if key in patch:
                setattr(self, key, patch[key])
        self.sort = normalize_sort(self.sort)
        self.members = list(dict.fromkeys(self.members or []))
        self.modified = utc_now_iso()

    def visible_to(self, user_id: str | None) -> bool:
        """Whether the list belongs in the overview of `user_id` (unknown users see everything)."""
        return not self.members or user_id is None or user_id in self.members

    def as_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "group": self.group,
            "color": self.color,
            "icon": self.icon,
            "position": self.position,
            "sort": self.sort,
            "members": list(self.members),
            "external_id": self.external_id,
            "created": self.created,
            "modified": self.modified,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> TaskList:
        result = cls(**{key: data[key] for key in cls.__dataclass_fields__ if key in data})
        result.sort = normalize_sort(result.sort)
        return result


def this_week_range(today: date, rolling: bool = False) -> tuple[date, date]:
    """First and last day of "This week": the calendar week, or with `rolling` today and the next seven days.

    Seven days and not six, so that on a Sunday next week's period ("week 45") is already in it.
    """
    if rolling:
        return today, today + timedelta(days=7)
    week = Period(Granularity.WEEK, today)
    return week.start, week.end


@dataclass(slots=True)
class Task:
    id: str
    list_id: str
    title: str
    notes: str = ""
    completed: bool = False
    priority: int = 0
    due: Period | None = None
    # Optional time of day, only meaningful for day periods ("HH:MM").
    due_time: str | None = None
    # Aware ISO datetime.
    reminder: str | None = None
    recurrence: Recurrence | None = None
    # Deprecated: ISO date of the day the task was added to the former "My Day". "Today" now shows what is
    # due; the field is kept so older clients can still send it.
    my_day: str | None = None
    steps: list[Step] = field(default_factory=list)
    categories: list[str] = field(default_factory=list)
    position: float = 0
    # Id in the system the task was imported from, to make imports idempotent.
    external_id: str | None = None
    # Files; changed only through the attachment endpoints, not by patches.
    attachments: list[Attachment] = field(default_factory=list)
    # Recurring tasks: the id shared by all occurrences (the first task's id; None = this task's own id).
    # An occurrence done ahead of time is a task of its own without recurrence and with this series.
    series: str | None = None
    # Recurring tasks: starts (ISO dates) of coming occurrences already done ahead of time; the recurrence
    # jumps over them. Changed only through `TaskCollection.set_occurrence`, not by patches.
    skipped: list[str] = field(default_factory=list)
    created: str = field(default_factory=utc_now_iso)
    modified: str = field(default_factory=utc_now_iso)
    completed_at: str | None = None

    EDITABLE = (
        "list_id", "title", "notes", "completed", "priority", "due", "due_time", "reminder",
        "recurrence", "my_day", "steps", "categories", "position",
    )

    def apply(self, patch: dict[str, Any]) -> None:
        """Apply a partial update in serialized form (as sent by clients)."""
        if "important" in patch and "priority" not in patch:
            # Legacy flag (older clients, stored data): important means high priority.
            patch = {**patch, "priority": PRIORITY_HIGH if patch["important"] else 0}
        for key in self.EDITABLE:
            if key not in patch:
                continue
            value = patch[key]
            match key:
                case "due":
                    value = Period.from_dict(value) if value else None
                case "recurrence":
                    value = Recurrence.from_dict(value) if value else None
                case "steps":
                    value = [Step.from_dict(step) for step in value]
                case "completed":
                    if value and not self.completed:
                        self.completed_at = utc_now_iso()
                    elif not value:
                        self.completed_at = None
            setattr(self, key, value)
        if self.due is None or self.due.granularity is not Granularity.DAY:
            self.due_time = None
        self.modified = utc_now_iso()

    def in_today(self, today: date, tz: tzinfo, overdue: bool = True, days_only: bool = False) -> bool:
        """The "Today" view: open tasks due by today, and those completed today.

        Overdue tasks are left out when `overdue` is false (they then have a view of their own). With
        `days_only` a period that ends today ("week 44" on a Sunday) belongs to "This week" instead.
        """
        if not self.due_by(today):
            return False
        if days_only and self.due.granularity is not Granularity.DAY and self.due.end >= today:
            return False
        if self.completed:
            return self.completed_on_or_after(today, tz)
        return overdue or not self.overdue(today)

    def in_this_week(self, today: date, tz: tzinfo, separate: bool = False, rolling: bool = False) -> bool:
        """The "This week" view: due by Sunday (overdue tasks included), and those completed this week.

        With `separate` it leaves out what "Today" shows when that only has days: overdue tasks and days due today.
        With `rolling` the week is today and the next seven days (see `this_week_range`).
        """
        start, end = this_week_range(today, rolling)
        if not self.due_by(end):
            return False
        if separate and (self.due.end < today or (self.due.granularity is Granularity.DAY and self.due.end == today)):
            return False
        return not self.completed or self.completed_on_or_after(start, tz)

    def in_this_month(self, today: date, tz: tzinfo, separate: bool = False, rolling: bool = False) -> bool:
        """The "This month" view: due by the end of the month; with `separate` only what is due after this week."""
        month = Period(Granularity.MONTH, today)
        if not self.due_by(month.end):
            return False
        if separate and self.due.end <= this_week_range(today, rolling)[1]:
            return False
        return not self.completed or self.completed_on_or_after(month.start, tz)

    def overdue(self, today: date) -> bool:
        """Open and due before today."""
        return not self.completed and self.due is not None and self.due.end < today

    def due_by(self, day: date) -> bool:
        """Whether the task has to be done by the end of `day` (overdue tasks included)."""
        return self.due is not None and self.due.end <= day

    def completed_on_or_after(self, day: date, tz: tzinfo) -> bool:
        if not self.completed_at:
            return False
        return datetime.fromisoformat(self.completed_at).astimezone(tz).date() >= day

    @property
    def series_id(self) -> str:
        return self.series or self.id

    def next_occurrence(self, today: date, resolve: CustomResolver | None = None) -> Task | None:
        """A fresh copy for the next due period of a recurring task, or None.

        Occurrences done ahead of time (`skipped`) are left out: the copy gets the first one after them.
        """
        if self.recurrence is None or self.due is None:
            return None
        due = self.recurrence.next_period(self.due, today, resolve)
        for _ in range(1000):
            if due.start.isoformat() not in self.skipped:
                break
            following = self.recurrence.next_period(due, today, resolve)
            if following.start <= due.start:
                break
            due = following
        task = self.occurrence_at(due)
        task.recurrence = self.recurrence.copy()
        # Still the same week: one more completed. A new period starts counting again.
        task.recurrence.done = self.recurrence.done + 1 if due.start == self.due.start else 0
        task.skipped = [day for day in self.skipped if day > due.start.isoformat()]
        if self.reminder:
            offset = due.start - self.due.start
            task.reminder = (datetime.fromisoformat(self.reminder) + timedelta(days=offset.days)).isoformat()
        return task

    def coming_occurrences(self, count: int, today: date, resolve: CustomResolver | None = None) -> list[Period]:
        """The next `count` due periods after the current one, including those done ahead of time."""
        if self.recurrence is None or self.due is None:
            return []
        result: list[Period] = []
        period = self.due
        while len(result) < count:
            following = self.recurrence.next_period(period, today, resolve, advance=True)
            if following.start <= period.start:
                break
            result.append(following)
            period = following
        return result

    def occurrence_at(self, due: Period) -> Task:
        """A copy of this task due in `due`, without recurrence, reminder or attachments, in the same series."""
        return Task(
            id=new_id(),
            list_id=self.list_id,
            title=self.title,
            notes=self.notes,
            priority=self.priority,
            due=due,
            due_time=self.due_time if due.granularity is Granularity.DAY else None,
            steps=[Step(new_id(), step.title) for step in self.steps],
            categories=list(self.categories),
            position=self.position,
            series=self.series_id,
        )

    def as_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "list_id": self.list_id,
            "title": self.title,
            "notes": self.notes,
            "completed": self.completed,
            "priority": self.priority,
            # Deprecated: kept for clients that still show a star.
            "important": self.priority >= PRIORITY_HIGH,
            "due": self.due.as_dict() if self.due else None,
            "due_time": self.due_time,
            "reminder": self.reminder,
            "recurrence": self.recurrence.as_dict() if self.recurrence else None,
            "my_day": self.my_day,
            "steps": [step.as_dict() for step in self.steps],
            "categories": self.categories,
            "position": self.position,
            "external_id": self.external_id,
            "attachments": [attachment.as_dict() for attachment in self.attachments],
            "series": self.series,
            "skipped": list(self.skipped),
            "created": self.created,
            "modified": self.modified,
            "completed_at": self.completed_at,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Task:
        task = cls(id=data["id"], list_id=data["list_id"], title=data["title"])
        task.apply(data)
        for key in ("external_id", "series", "created", "modified", "completed_at"):
            if key in data:
                setattr(task, key, data[key])
        task.skipped = sorted(set(data.get("skipped") or ()))
        task.attachments = [Attachment.from_dict(item) for item in data.get("attachments") or []]
        return task
