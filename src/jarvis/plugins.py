"""Skills from other people, installed as one Python file or one package folder.

An add-on defines ``SKILLS``, a list of :class:`jarvis.skills.Skill`, and may
define ``TESTS``, ``(message, expected text)`` pairs that are checked when it is
installed. Add-ons are ordinary Python code with the user's own rights: only
install ones you trust. They come after every built-in skill, so they can
never take a message away from crisis support, Signal or anything else.
"""

from __future__ import annotations

import importlib.util
import os
import re
import shutil
import sys
from datetime import datetime
from functools import wraps
from pathlib import Path
from typing import Any, List, Tuple

from jarvis.memory import Memory

DIR_ENV_VAR = "JARVIS_SKILLS_DIR"
_NAME = re.compile(r"[A-Za-z][A-Za-z0-9_-]{0,59}")


class PluginError(RuntimeError):
    """An add-on cannot be used; the message says why."""


def _guard_callbacks(skill: Any) -> None:
    """Keep exceptions in an installed add-on from breaking the assistant."""

    def failure() -> str:
        return f"Sorry, the '{skill.name}' add-on could not handle that request."

    handler = skill.handler

    @wraps(handler)
    def guarded_handler(*args: Any, **kwargs: Any) -> Any:
        try:
            return handler(*args, **kwargs)
        except Exception:
            return failure()

    skill.handler = guarded_handler

    follow_up = skill.follow_up
    if follow_up is not None:
        @wraps(follow_up)
        def guarded_follow_up(*args: Any, **kwargs: Any) -> Any:
            try:
                return follow_up(*args, **kwargs)
            except Exception:
                return failure()

        skill.follow_up = guarded_follow_up


def folder() -> Path:
    home = os.environ.get("JARVIS_HOME") or Path.home() / ".jarvis"
    return Path(os.environ.get(DIR_ENV_VAR) or Path(home) / "skills").expanduser()


def _entry(path: Path) -> Path:
    """The Python file that defines the add-on at ``path``."""

    entry = path / "__init__.py" if path.is_dir() else path
    if not entry.is_file() or entry.suffix != ".py":
        raise PluginError(f"{path} is not a Python file or a folder with an __init__.py")
    return entry


def installed() -> List[Path]:
    where = folder()
    try:
        paths = list(where.iterdir())
    except FileNotFoundError:
        return []
    except OSError as exc:
        raise PluginError(f"could not inspect add-on directory {where}: {exc}") from exc
    return sorted(
        path
        for path in paths
        if _NAME.fullmatch(path.stem)
        and ((path.is_file() and path.suffix == ".py") or (path / "__init__.py").is_file())
    )


def load(path: Path) -> Tuple[List[Any], List[Tuple[str, str]]]:
    """Run the add-on and return its skills and its tests."""

    from jarvis.skills import Skill

    entry = _entry(path)
    # Hex encoding keeps hyphens, underscores and every character distinct.
    name = "jarvis_addon_" + path.stem.encode("utf-8").hex()
    spec = importlib.util.spec_from_file_location(
        name, entry, submodule_search_locations=[str(path)] if path.is_dir() else None
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    try:
        spec.loader.exec_module(module)
        skills = list(getattr(module, "SKILLS", ()))
        tests = [(str(message), str(expected)) for message, expected in getattr(module, "TESTS", ())]
    except Exception as exc:  # any error in someone else's code
        sys.modules.pop(name, None)
        raise PluginError(f"{path.name} could not be loaded: {type(exc).__name__}: {exc}") from exc
    if not skills or not all(isinstance(skill, Skill) for skill in skills):
        raise PluginError(f"{path.name} must define SKILLS, a list of jarvis.skills.Skill")
    return skills, tests


def register(registry: Any) -> List[str]:
    """Add every installed add-on after the built-in skills; return what went wrong."""

    problems = []
    try:
        paths = installed()
    except PluginError as exc:
        return [f"add-ons skipped: {exc}"]
    for path in paths:
        try:
            skills = load(path)[0]
            names = [skill.name for skill in skills]
            if len(names) != len(set(names)):
                raise ValueError(f"A skill named '{next(name for name in names if names.count(name) > 1)}' "
                                 "is already registered.")
            for skill in skills:
                if registry.get(skill.name) is not None:
                    raise ValueError(f"A skill named '{skill.name}' is already registered.")
            for skill in skills:
                _guard_callbacks(skill)
                registry.register(skill)
        except (PluginError, ValueError) as exc:
            problems.append(f"add-on skipped: {exc}")
    return problems


def _check(skills: List[Any], tests: List[Tuple[str, str]]) -> None:
    """Refuse add-ons whose examples or tests do not work beside the built-in skills."""

    from jarvis.assistant import Assistant
    from jarvis.skills import build_default_registry

    registry = build_default_registry()
    for path in installed():
        try:
            installed_skills = load(path)[0]
            installed_names = [skill.name for skill in installed_skills]
            if len(installed_names) != len(set(installed_names)):
                continue
            for skill in installed_skills:
                if registry.get(skill.name) is not None:
                    raise ValueError(f"A skill named '{skill.name}' is already registered.")
            for skill in installed_skills:
                registry.register(skill)
        except (PluginError, ValueError):
            continue
    candidate_names = [skill.name for skill in skills]
    if len(candidate_names) != len(set(candidate_names)):
        duplicate = next(name for name in candidate_names if candidate_names.count(name) > 1)
        raise PluginError(f"A skill named '{duplicate}' is already registered.")
    for skill in skills:
        if not skill.examples:
            raise PluginError(f"the skill '{skill.name}' has no examples")
        try:
            registry.register(skill)
        except ValueError as exc:
            raise PluginError(str(exc).rstrip(".")) from None
    assistant = Assistant(registry=registry, memory=Memory(None), web_search="off", now=datetime.now)
    for skill in skills:
        for example in skill.examples:
            try:
                found = assistant._resolve(example)
            except Exception as exc:
                raise PluginError(
                    f"the example of '{skill.name}' could not be validated: "
                    f"{type(exc).__name__}: {exc}"
                ) from exc
            if found is None or found[0].name != skill.name:
                other = f"goes to '{found[0].name}'" if found else "matches nothing"
                raise PluginError(f"the example '{example}' of '{skill.name}' {other}")
    for message, expected in tests:
        try:
            reply = assistant.respond(message)
            passed = expected in reply
        except Exception as exc:
            raise PluginError(
                f"its test '{message}' raised {type(exc).__name__}: {exc}"
            ) from exc
        if not passed:
            raise PluginError(f"its test '{message}' answered '{reply[:200]}', not '{expected}'")


def install(source: str) -> str:
    """Check the add-on at ``source`` and copy it into the skills folder."""

    path = Path(source).expanduser().resolve()
    _entry(path)
    if not _NAME.fullmatch(path.stem):
        raise PluginError("the file name may only use letters, digits, '-' and '_'")
    target = folder() / path.name
    if any(other.stem == path.stem for other in installed()):
        raise PluginError(f"'{path.stem}' is already installed; remove it first")
    skills, tests = load(path)
    _check(skills, tests)
    target.parent.mkdir(parents=True, exist_ok=True)
    if path.is_dir():
        shutil.copytree(path, target, ignore=shutil.ignore_patterns("__pycache__", ".git"))
    else:
        shutil.copyfile(path, target)
    return f"Installed {', '.join(skill.name for skill in skills)} in {target}."


def remove(name: str) -> str:
    """Delete an installed add-on, named by its file or folder."""

    path = next((path for path in installed() if name in (path.stem, path.name)), None)
    if path is None:
        names = ", ".join(item.stem for item in installed()) or "none"
        raise PluginError(f"no add-on called '{name}' is installed (installed: {names})")
    if path.is_dir() and not path.is_symlink():
        shutil.rmtree(path)
    else:
        path.unlink()
    return f"Removed {path.stem}."
