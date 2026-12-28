import re
from dataclasses import dataclass

TARGETS = ("postgres", "oracle")
MODES = ("read", "write")
PROFILES = (None, "odoo")
DEFAULT_ICU_COLLATIONS = ("en-US-x-icu", "und-x-icu")
MAX_BYTES = 200 * 1024
LANG = re.compile(r"[A-Za-z0-9_@.-]+")


class Unavailable(Exception):
    """translate() was called while the version guard fails (sqlglot is missing, does not load, or is another
    version)."""


def _plain(text):
    return str.__str__(text)


@dataclass(frozen=True)
class Options:
    text_rules: bool = True        # ignored in Write (always True)
    lang: str = "en_US"            # O01 (Odoo profile)
    company: int = 1               # O02 (Odoo profile)
    nchar_keep: bool = False       # L04: keep N'..' on Oracle, also a text that fits the character set (the user)
    # T03, T04 on PostgreSQL: the ICU collations that the target database has. A caller passes the names that it read
    # from pg_catalog.pg_collation (() when not known: the rules then use the form without ICU). The default (both
    # names) is the test engines and the documented form, for callers that do not read the target.
    icu_collations: tuple = DEFAULT_ICU_COLLATIONS
    # L04 on Oracle: the NLS_CHARACTERSET of the home database (a caller passes it, "unknown" when it cannot read
    # it: then only ASCII fits; None: not given, no check, as for a Unicode database). N'..' is kept for a text with
    # a character that this character set, or the unknown character set of a database link of the statement, cannot
    # store (W28).
    charset: str = None
    # None (default) or "odoo": the Odoo profile reads the Odoo flags of a PostgreSQL catalogue document (the O rules,
    # W12, W13); without it these flags are ignored (tsql_schema.for_profile).
    profile: str = None
    # W08 on PostgreSQL: True when the caller runs the statement in a session whose time zone is UTC; W08 then has
    # the text W08_session_utc instead of the advice to set the session time zone. It changes no SQL.
    session_utc: bool = False

    def __post_init__(self):
        for name in ("text_rules", "nchar_keep", "session_utc"):
            self._require(name, isinstance(getattr(self, name), bool), "True or False")
        self._require("lang", isinstance(self.lang, str) and LANG.fullmatch(self.lang) is not None,
                      "a language code (letters, digits and _ @ . -)")
        self._require("company", isinstance(self.company, int) and not isinstance(self.company, bool)
                      and self.company > 0, "a company id (an int above 0)")
        self._require("icu_collations", isinstance(self.icu_collations, (tuple, list))
                      and all(isinstance(name, str) for name in self.icu_collations), "a tuple or a list of names")
        self._require("charset", self.charset is None or isinstance(self.charset, str), "None or a name")
        self._require("profile", self.profile in PROFILES, "None or 'odoo'")
        object.__setattr__(self, "lang", _plain(self.lang))
        object.__setattr__(self, "company", int(self.company))
        object.__setattr__(self, "icu_collations", tuple(map(_plain, self.icu_collations)))
        object.__setattr__(self, "charset", None if self.charset is None else _plain(self.charset))

    def _require(self, name, good, what):
        if not good:
            raise ValueError("%s must be %s, not %r" % (name, what, getattr(self, name)))
