"""The test data holds no real-world contact or host value: e-mail addresses use the reserved example domains
(RFC 2606), and the SQL Server values of the environment (server name, host name) are synthetic."""

import json
import re
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
EMAIL = re.compile(r"[A-Za-z0-9._%'+-]+@([A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+)")
RESERVED = ("example.com", "example.org", "example.net")
DATA = sorted([HERE / "tsql_fixture" / "fixture.py", *(HERE / "tsql_fixture" / "extras").glob("*.sql"),
               *(HERE / "tsql_corpus").glob("*.json"), *(ROOT / "tools").glob("*.json")])


def reserved(domain):
    """True for a reserved example domain or a subdomain of one (``mail.example.org``), not ``notexample.com``."""
    domain = domain.lower()
    return any(domain == name or domain.endswith("." + name) for name in RESERVED)


def test_reserved_domain_check():
    assert reserved("example.com") and reserved("Mail.Example.ORG") and reserved("a.b.example.net")
    assert not any(reserved(EMAIL.fullmatch(address).group(1)) for address in (
        "person@notexample.com", "person@example.com.invalid", "person@example.org.test"))


def test_email_addresses_use_reserved_domains():
    found = {}
    for path in DATA:
        for match in EMAIL.finditer(path.read_text(encoding="utf-8")):
            if not reserved(match.group(1)):
                found.setdefault(path.name, set()).add(match.group(0))
    assert not found, found


def _case(category, case_id):
    doc = json.loads((HERE / "tsql_corpus" / ("%s.json" % category)).read_text(encoding="utf-8"))
    return next(case for case in doc["cases"] if case["id"] == case_id)


def test_environment_values_are_synthetic():
    case = _case("query", "query/m15_servername_host")
    assert case["tsql"] == "SELECT @@SERVERNAME AS s, HOST_NAME() AS h"
    assert case["expect"]["mssql"]["rows"] == [["test-server", "test-host"]]
    names = json.loads((ROOT / "tools" / "tsql_sqlserver_names.json").read_text(encoding="utf-8"))["call"]
    assert names["HOST_NAME"][2] == "[['test-host']]" and names["PUBLISHINGSERVERNAME"][2] == "[['test-server']]"
    arity = json.loads((ROOT / "tools" / "tsql_sqlserver_arity.json").read_text(encoding="utf-8"))["functions"]
    assert arity["PUBLISHINGSERVERNAME"][0][2] == "[['test-server']]"
