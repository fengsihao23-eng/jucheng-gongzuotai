"""只扩大项目利润内的经营报表范围，不改变用户的菜单、项目团队或原始账表权限。"""

ALL = "profit:all_statements"
SECTIONS = ("operating", "management", "review")


def all_statements(p):
    return ALL in p.buttons and any(p.has_section("profit", s) for s in SECTIONS)


def editable(p):
    return all_statements(p) and (p.has_section("profit", "management") or p.has_section("profit", "review"))


def can_review(p):
    return p.has_section("profit", "review") and (all_statements(p) or p.can("cost:write") or p.can("tax:upload"))


def writable(p, metric):
    return editable(p) or p.can("tax:upload" if metric == "tax" else "cost:write")
