from . import tsql_dates
from . import tsql_dialects
from . import tsql_dml
from . import tsql_expr
from . import tsql_literals
from . import tsql_odoo
from . import tsql_query

# -- rule lists in the order of the steps P8 to P12 -----------------------------------------------------------

P8_RULES = tsql_dates.LITERAL_RULES + tsql_literals.LITERAL_RULES + tsql_expr.LITERAL_RULES
P9_RULES = tsql_expr.EXPR_RULES + tsql_dates.EXPR_RULES + tsql_odoo.EXPR_RULES
P10_RULES = tsql_query.QUERY_RULES
P11_RULES = tsql_query.TEXT_RULES
ORDER_RULES = tsql_query.ORDER_RULES
P12_RULES = tsql_dml.WRITE_RULES
RULE_MODULES = (tsql_expr, tsql_dates, tsql_query, tsql_odoo, tsql_dml, tsql_literals)
# optional text rules of the modules for P2 (after the core rewrites of a batch)
PREPASS_RULES = [rule for module in RULE_MODULES for rule in getattr(module, "PREPASS_RULES", [])]


def _install_generators():
    seen = {}
    for module in RULE_MODULES:
        for attr, target in (("GENERATOR_ORACLE", "oracle"), ("GENERATOR_POSTGRES", "postgres")):
            mapping = getattr(module, attr, None) or {}
            for cls in mapping:
                if (target, cls) in seen:
                    raise RuntimeError("generator transform %s/%s is registered by %s and %s"
                                       % (target, cls.__name__, seen[(target, cls)], module.__name__))
                seen[(target, cls)] = module.__name__
            tsql_dialects.install_transforms(target, mapping)
        methods = getattr(module, "GENERATOR_METHODS", None) or {}
        for key in methods:
            if key in seen:
                raise RuntimeError("generator method %s is registered by %s and %s"
                                   % (key, seen[key], module.__name__))
            seen[key] = module.__name__
        tsql_dialects.install_methods(methods)


_install_generators()
