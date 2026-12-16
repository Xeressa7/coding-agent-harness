"""Turkish help screens and parse errors: Typer prints some text itself.

Typer's own messages go through gettext, so their `_` is pointed at a lookup into
`copy.CLI_FRAMEWORK_TEXTS`. The Click copy bundled in Typer has fixed English messages instead:
those are rewritten where they are shown (help option, usage line, error panel). A text that is
not in the tables stays as the library wrote it. Typer's bundled Click and `rich_utils` are
internals: when a Typer release moves them, `install` gives up and the English texts stay.
"""

import re
import sys
from collections.abc import Callable
from typing import Any, cast

from openhood.cli import copy

_installed = False
_ENGLISH_HELP_OPTION = "Show this message and exit."
_USAGE_PREFIX = "Usage: "
_ERROR_PATTERNS = tuple((re.compile(pattern), text) for pattern, text in copy.CLI_ERROR_PATTERNS)

# typer.rich_utils reads these once at import, so the swap rewrites them in place.
_RICH_CONSTANTS = (
    "DEPRECATED_STRING",
    "DEFAULT_STRING",
    "ENVVAR_STRING",
    "REQUIRED_LONG_STRING",
    "ARGUMENTS_PANEL_TITLE",
    "OPTIONS_PANEL_TITLE",
    "COMMANDS_PANEL_TITLE",
    "ERRORS_PANEL_TITLE",
    "ABORTED_TEXT",
    "RICH_HELP",
)


def translate(message: str) -> str:
    return copy.CLI_FRAMEWORK_TEXTS.get(message, message)


def translate_error(message: str) -> str:
    """One parse error message in Turkish; unknown messages come back unchanged."""
    for pattern, text in _ERROR_PATTERNS:
        match = pattern.match(message)
        if match:
            values = match.groupdict()
            if "rest" in values:
                values["rest"] = translate_error(values["rest"])
            if "kind" in values:
                values["kind"] = copy.CLI_TYPE_NAMES.get(values["kind"], values["kind"])
            return text.format(**values)
    return message


def _point_gettext_at_table() -> None:
    for name, module in list(sys.modules.items()):
        if name.split(".")[0] != "typer":
            continue
        if getattr(getattr(module, "_", None), "__module__", "") == "gettext":
            vars(module)["_"] = translate


def _translate_type_names(click_types: Any) -> None:
    """`<str>` becomes `<metin>`: the name is what Typer prints for a value's type."""
    names = copy.CLI_TYPE_NAMES
    for cls in cast("dict[str, Any]", vars(click_types)).values():
        own = vars(cls).get("name") if isinstance(cls, type) else None
        if isinstance(own, str) and own in names:
            cls.name = names[own]
    from typer.models import TyperPath

    path_init = TyperPath.__init__

    def init(self: Any, *args: Any, **kwargs: Any) -> None:
        path_init(self, *args, **kwargs)
        self.name = names.get(self.name, self.name)

    TyperPath.__init__ = init


class _RangeString(str):
    """` [{}]` around a range: `x>=1` reads `en az 1`."""

    def format(self, *args: Any, **kwargs: Any) -> str:
        return super().format(*(_range_text(str(a)) for a in args), **kwargs)


def _range_text(text: str) -> str:
    for pattern, template in copy.CLI_RANGE_PATTERNS:
        match = re.match(pattern, text)
        if match:
            return template.format(**match.groupdict())
    return text


def _with_translated_error(original: Callable[[Any], None]) -> Callable[[Any], None]:
    def wrapper(error: Any) -> None:
        format_message = error.format_message
        error.format_message = lambda: translate_error(format_message())
        original(error)

    return wrapper


def _with_usage_prefix(original: Callable[..., None]) -> Callable[..., None]:
    def wrapper(self: Any, prog: str, args: str = "", prefix: str | None = None) -> None:
        for english, turkish in copy.CLI_USAGE_PIECES.items():
            args = args.replace(english, turkish)
        original(self, prog, args, copy.CLI_USAGE_PREFIX if prefix is None else prefix)

    return wrapper


def _with_help_option_text(original: Callable[..., Any]) -> Callable[..., Any]:
    def wrapper(self: Any, ctx: Any) -> Any:
        option = original(self, ctx)
        if option is not None and option.help == _ENGLISH_HELP_OPTION:
            option.help = copy.CLI_HELP_OPTION
        return option

    return wrapper


def _with_completion_help(
    original: Callable[[], tuple[Any, Any]],
) -> Callable[[], tuple[Any, Any]]:
    def wrapper() -> tuple[Any, Any]:
        params = original()
        for param in params:
            param.help = copy.CLI_COMPLETION_HELP.get(param.help, param.help)
        return params

    return wrapper


def install() -> None:
    """Idempotent; call once before the Typer app runs. Never raises: no Turkish beats a crash."""
    global _installed
    if _installed:
        return
    _installed = True
    try:
        _install()
    except (ImportError, AttributeError):
        return


def _install() -> None:
    import typer.main
    import typer.rich_utils as rich_utils
    from typer._click import core as click_core
    from typer._click import formatting as click_formatting
    from typer._click import types as click_types

    _point_gettext_at_table()
    _translate_type_names(click_types)
    rich_utils.RANGE_STRING = _RangeString(rich_utils.RANGE_STRING)
    for name in _RICH_CONSTANTS:
        setattr(rich_utils, name, translate(getattr(rich_utils, name)))
    usage = copy.CLI_USAGE_PREFIX
    rich_utils.OptionHighlighter.highlights = [
        *(h for h in rich_utils.OptionHighlighter.highlights if _USAGE_PREFIX not in h),
        rf"(?P<usage>{usage})",
    ]
    rich_utils.rich_format_error = _with_translated_error(rich_utils.rich_format_error)
    click_formatting.HelpFormatter.write_usage = _with_usage_prefix(
        click_formatting.HelpFormatter.write_usage
    )
    click_core.Command.get_help_option = _with_help_option_text(click_core.Command.get_help_option)
    typer.main.get_install_completion_arguments = _with_completion_help(
        typer.main.get_install_completion_arguments
    )
