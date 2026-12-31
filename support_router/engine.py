"""Project-isolated routing. No business APIs, model calls or chat history."""

import hashlib
import re
import unicodedata
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

Name = Annotated[str, StringConstraints(pattern=r"^[A-Za-z][A-Za-z0-9._-]{0,63}$")]
Project = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_-]{0,39}$")]
Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=300)]
Kind = Literal["answer", "clarify", "action", "fallback"]


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Intent(Model):
    kind: Kind
    reply: str = Field(min_length=1, max_length=600, pattern=r"^[^\r\n]+$")
    examples: list[Text] = Field(default_factory=list)
    options: list[Name] = Field(default_factory=list, max_length=8)
    action: Name | None = None


class Pattern(Model):
    intent: Name
    pattern: str = Field(min_length=1)
    unless: str | None = None


class Check(Model):
    """Downgrade a tentative match to a question, never to another action."""

    targets: dict[Name, Name] = Field(min_length=1)
    pattern: str = Field(min_length=1)
    unless: str | None = None


class ChoiceRetry(Model):
    after: list[Name] = Field(min_length=1)
    pattern: str = Field(min_length=1)
    prefix: str = Field(min_length=1, max_length=80, pattern=r"^[^\r\n]+$")


class Topic(Model):
    name: str = Field(pattern=r"^[a-z][a-z0-9_]{0,23}$")
    inherit_from: list[Name] = Field(default_factory=list)
    pattern: str = Field(min_length=1)
    unless: str | None = None
    options: list[Name] | None = Field(default=None, max_length=8)
    reply: str | None = Field(default=None, min_length=1, max_length=600, pattern=r"^[^\r\n]+$")


class Followup(Model):
    after: list[Name] = Field(min_length=1)
    topic: Topic | None = None
    standalone: bool = False
    choices: dict[str, Name] = Field(min_length=1)


class Combination(Model):
    when: list[Name] = Field(min_length=2)
    intent: Name


class Knowledge(Model):
    project: Project
    fallback: Name
    intents: dict[Name, Intent] = Field(min_length=1)
    aliases: dict[str, str] = Field(default_factory=dict)
    correction: str | None = None
    boundary: str | list[str] = r"[,。!;?、:]+"
    filler: str | None = None
    reset: str | None = None
    priority: list[Name] = Field(default_factory=list)
    courtesy: list[Name] = Field(default_factory=list)
    denials: dict[Name, list[Name]] = Field(default_factory=dict)
    denial_scopes: dict[Name, dict[str, list[Name]]] = Field(default_factory=dict)
    retractions: list[Pattern] = Field(default_factory=list)
    checks: list[Check] = Field(default_factory=list)
    combinations: list[Combination] = Field(default_factory=list)
    multiple: Name | None = None
    whole: list[Pattern] = Field(default_factory=list)
    # A short ordinal is only meaningful after a prompt offering those choices.
    choice_aliases: dict[Text, str] = Field(default_factory=dict)
    choice_retry: ChoiceRetry | None = None
    followups: list[Followup] = Field(default_factory=list)
    rules: list[Pattern] = Field(default_factory=list)


class Turn(Model):
    text: Text
    context: str | None = Field(default=None, max_length=160)


class Result(Model):
    project: Project
    revision: str
    intent: Name
    kind: Kind
    reply: str
    action: Name | None
    options: list[Name]
    source: Literal["exact", "rule", "followup", "combination", "fallback"]
    context: str | None


def _patterns(rows: list[Pattern]):
    return [
        (
            row.intent,
            re.compile(row.pattern),
            re.compile(row.unless) if row.unless else None,
        )
        for row in rows
    ]


def _scan(patterns, value):
    for intent, match, exclude in patterns:
        if match.search(value) and not (exclude and exclude.search(value)):
            return intent
    return None


def _splitter(pattern):
    if not pattern:
        return None
    compiled = re.compile(pattern)
    if compiled.groups or compiled.search(""):
        raise ValueError("分句与改口规则不能有捕获组或匹配空输入")
    return compiled


class Router:
    """Build indexes once per revision. A turn never changes shared state."""

    @classmethod
    def load(cls, path: Path):
        # Equivalent checkouts (LF/CRLF and optional UTF-8 BOM) must share context.
        raw = path.read_text(encoding="utf-8-sig").encode("utf-8")
        spec = Knowledge.model_validate_json(raw)
        if spec.project != path.stem:
            raise ValueError("项目编号必须和 JSON 文件名一致")
        return cls(spec, hashlib.sha256(raw).hexdigest()[:12])

    def __init__(self, spec: Knowledge, revision: str):
        self.spec = spec
        self.revision = revision
        self.prefix = f"{spec.project}/{revision}/"
        # Keep long project-specific boundaries readable. Compile all alternatives
        # once, preserving their order and the existing single-regex format.
        boundary = spec.boundary
        if isinstance(boundary, list):
            boundary = "|".join(f"(?:{part})" for part in boundary)
        self.split = _splitter(boundary)
        if not self.split:
            raise ValueError("分句规则不能为空")
        self.correct = _splitter(spec.correction)
        self.filler = re.compile(spec.filler) if spec.filler else None
        self.reset = re.compile(spec.reset) if spec.reset else None
        self.whole = _patterns(spec.whole)
        self.rules = _patterns(spec.rules)
        self.retractions = _patterns(spec.retractions)
        self.checks = {}
        for check in spec.checks:
            pattern = re.compile(check.pattern)
            exclude = re.compile(check.unless) if check.unless else None
            for candidate, question in check.targets.items():
                if candidate not in spec.intents or question not in spec.intents:
                    raise ValueError("核实规则引用了未定义的意图")
                if spec.intents[question].kind != "clarify" or candidate in spec.denials:
                    raise ValueError("核实规则只能将非否定意图改为澄清")
                self.checks.setdefault(candidate, []).append((question, pattern, exclude))
        if any(rule.intent not in spec.denials for rule in spec.retractions):
            raise ValueError("撤回规则必须指向已配置的否定意图")
        self.choices = [
            (word, re.compile(pattern)) for word, pattern in spec.choice_aliases.items()
        ]
        self.scopes = {}
        self.exact = {}
        self.followups = {}
        self.topics = {}
        self.topic_parents = {}
        self.combinations = {}
        references = {spec.fallback, *spec.priority, *spec.courtesy, *spec.denials}
        references.update(r.intent for r in spec.whole + spec.rules)
        for targets in spec.denials.values():
            references.update(targets)
        for denial, scopes in spec.denial_scopes.items():
            if denial not in spec.denials:
                raise ValueError(f"{denial} 不是已配置的否定意图")
            self.scopes[denial] = []
            for expression, targets in scopes.items():
                pattern = re.compile(expression)
                if pattern.search("") or not targets:
                    raise ValueError("否定范围须有匹配条件和对应意图")
                self.scopes[denial].append((pattern, targets))
                references.update(targets)
        if spec.multiple:
            references.add(spec.multiple)
        for combo in spec.combinations:
            references.update([*combo.when, combo.intent])
            key = frozenset(combo.when)
            if key in self.combinations or len(key) != len(combo.when):
                raise ValueError("同一组合只能配置一次且不能重复意图")
            self.combinations[key] = combo.intent
        for followup in spec.followups:
            references.update([*followup.after, *followup.choices.values()])
            for previous in followup.after:
                if topic := followup.topic:
                    references.update(topic.inherit_from)
                    context = f"{previous}.{topic.name}"
                    if (
                        len(context) > 64
                        or context in spec.intents
                        or context in self.topic_parents
                    ):
                        raise ValueError("追问主题过长或重复")
                    pattern = re.compile(topic.pattern)
                    if pattern.search(""):
                        raise ValueError("追问主题不能匹配空输入")
                    unless = re.compile(topic.unless) if topic.unless else None
                    self.topics.setdefault(previous, []).append((context, pattern, unless, topic))
                    self.topic_parents[context] = previous
                    previous = context
                self.followups.setdefault(previous, []).extend(
                    (re.compile(pattern), intent, followup.standalone)
                    for pattern, intent in followup.choices.items()
                )
        for context, parent in self.topic_parents.items():
            self.followups[context].extend(self.followups.get(parent, ()))
        missing = references - spec.intents.keys()
        if missing:
            raise ValueError(f"未定义的意图 {sorted(missing)}")
        self.retry = None
        if retry := spec.choice_retry:
            self.retry = re.compile(retry.pattern)
            if self.retry.fullmatch(""):
                raise ValueError("重选规则不能匹配空输入")
            for context in retry.after:
                parent = self.topic_parents.get(context, context)
                if context not in self.followups or spec.intents[parent].kind == "action":
                    raise ValueError("只有已配置的非操作追问才允许重选")
                reply = spec.intents[parent].reply
                for name, _, _, topic in self.topics.get(parent, ()):
                    if name == context:
                        reply = topic.reply or reply
                if len(retry.prefix + reply) > 600:
                    raise ValueError("重选提示加答复过长")
        if spec.intents[spec.fallback].kind != "fallback":
            raise ValueError("兜底意图必须为 fallback")
        if "" in spec.aliases:
            raise ValueError("别名不能为空")
        for name, item in spec.intents.items():
            if (item.kind == "action") != bool(item.action):
                raise ValueError(f"{name} 的 action 与 kind 不匹配")
            for example in item.examples:
                phrase = self.normalize(example)
                if not phrase or self.exact.setdefault(phrase, name) != name:
                    raise ValueError(f"{name} 有空问法或与其他意图重复")

    def normalize(self, value: str) -> str:
        value = "".join(unicodedata.normalize("NFKC", value).lower().split())
        for alias, word in self.spec.aliases.items():
            value = value.replace(alias, word)
        return value

    def _match(self, part, previous, *, single=True):
        choice = part
        if previous in self.followups:
            for word, pattern in self.choices:
                if pattern.fullmatch(part):
                    choice = word
                    break
        for pattern, intent, standalone in self.followups.get(previous, ()):
            if (single or not standalone) and pattern.fullmatch(choice):
                return intent, "followup"
        # Retry a displayed menu only after normal choices failed. Preserve
        # the exact topic (including option order) rather than guessing a rank.
        if self.retry and previous in self.spec.choice_retry.after and self.retry.fullmatch(part):
            return self.topic_parents.get(previous, previous), "retry"
        if part in self.exact:
            return self.exact[part], "exact"
        return _scan(self.rules, part), "rule"

    def _classify(self, value, previous):
        spec = self.spec
        fallback = (spec.fallback, "fallback")
        if not value or len(value) > 300:
            return fallback
        # Explicitly configured whole sentences can include punctuation or conjunctions.
        if value in self.exact:
            return self._match(value, previous)
        combined = _scan(self.whole, value)
        if combined:
            return combined, "rule"
        active = {}
        denial = courtesy = None
        unknown = False
        parts = [
            part
            for part in self.split.split(value)
            if part and not (self.filler and self.filler.fullmatch(part))
        ]
        for part in parts:
            # “Yes, wait” is not a standalone confirmation. Keep trailing
            # unknown words in the count, even when they do not route.
            intent, source = self._match(part, previous, single=len(parts) == 1)
            # Short retractions such as “先别转” have meaning only when an
            # associated request is pending in this turn or the last prompt.
            for denial_name, pattern, exclude in self.retractions:
                targets = spec.denials[denial_name]
                if (
                    pattern.fullmatch(part)
                    and (previous in targets or any(target in active for target in targets))
                    and not (exclude and exclude.search(part))
                ):
                    intent, source = denial_name, "rule"
                    break
            if intent in self.checks and (question := _scan(self.checks[intent], part)):
                intent, source = question, "rule"
            if not intent:
                unknown = True
            elif intent in spec.courtesy:
                courtesy = (intent, source)
            elif intent in spec.denials:
                if self.reset and self.reset.fullmatch(part):
                    active.clear()
                # “查订单，不要念购物车” withdraws only the cart request.
                scoped = {
                    target
                    for pattern, targets in self.scopes.get(intent, ())
                    if pattern.search(part)
                    for target in targets
                }
                for target in scoped or spec.denials[intent]:
                    active.pop(target, None)
                denial = (intent, source)
            else:
                active[intent] = source
        # Only an explicitly configured combination overrides a priority.
        if len(active) > 1 and (combined := self.combinations.get(frozenset(active))):
            return combined, "combination"
        for intent in spec.priority:
            if intent in active:
                return intent, active[intent]
        if len(active) > 1:
            result = spec.multiple
            return (result, "combination") if result else fallback
        if active:
            return next(iter(active.items()))
        return denial or (courtesy if not unknown and courtesy else fallback)

    def route(self, turn: Turn) -> Result:
        context = turn.context or ""
        previous = context[len(self.prefix) :] if context.startswith(self.prefix) else None
        value = self.normalize(turn.text)
        if self.correct and len(value) <= 300 and value not in self.exact:
            value = self.correct.split(value)[-1]
        intent, source = self._classify(value, previous)
        retry = source == "retry"
        if retry:
            source = "followup"
        item = self.spec.intents[intent]
        context = intent if intent in self.followups else None
        reply, options = item.reply, item.options
        # Preserve only a configured topic, never raw words or account data.
        # A new, explicit question must not inherit the previous subtopic.
        if len(value) <= 300:
            for name, pattern, unless, topic in self.topics.get(intent, ()):
                if (
                    source == "followup" and (previous == name or previous in topic.inherit_from)
                ) or (pattern.search(value) and not (unless and unless.search(value))):
                    context, reply = name, topic.reply or reply
                    if topic.options is not None:
                        options = topic.options
                    break
        # A context is only a topic hint, scoped to this project's exact knowledge revision.
        if retry:
            reply = self.spec.choice_retry.prefix + reply
        return Result(
            project=self.spec.project,
            revision=self.revision,
            intent=intent,
            kind=item.kind,
            reply=reply,
            action=item.action,
            options=options,
            source=source,
            context=self.prefix + context if context else None,
        )
