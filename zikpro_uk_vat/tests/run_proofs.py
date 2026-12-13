"""Single-command proof runner — the standardized CI harness for this app.

Why this exists: the stock `FrappeTestCase` runner collides with the site's demo
2017-2018 Fiscal Year fixtures, so the app's coverage is written as executable
`prove_*` functions (each returns a dict of {check: bool}) invoked with
`bench execute`. This runner auto-discovers every `prove_*` across the tests
package, runs them, prints a summary, and exits NON-ZERO if any check fails — so
GitHub Actions turns red on a regression.

    bench --site <site> execute zikpro_uk_vat.tests.run_proofs.run

CI calls `run()`. It raises SystemExit(1) on any failure.
"""

import importlib
import io
import pkgutil
import traceback
import unittest

import frappe

# prove_* functions must run in a fixture-ready site (company, fiscal year
# 2017-2018, an enabled Customer + Supplier, VAT accounts). CI seeds these via
# ci_bootstrap.ensure_fixtures() before calling run().
_PKG = "zikpro_uk_vat.tests"
_SMOKE = "zikpro_uk_vat.smoke"
# Scripts in smoke/ that cannot run here, each with its reason. Printed on every run.
_NOT_RUN = {
    "hmrc_smoke": "files to the HMRC sandbox; needs a connected site",
    "verify_2fa_live": "needs a served site and a real browser login",
    "walk_a11y": "needs a served site, a browser and axe-core; run by hand for a release",
    "walk_companies": "needs a served site and a browser; run by hand for a release (see _two_company_site.py)",
}


_TAG = "LEDGERTEST"


def _purge_residue():
    """Clear leftover tagged test records in FK order so a prior partial run can't
    make a proof's own teardown fail (schedules reference adjustments; both must go
    before the invoices/ledger). No-op on a fresh CI site."""
    order = [
        ("VAT Adjustment Schedule", {"reason": ["like", f"%{_TAG}%"]}),
        ("VAT Adjustment", {"reason": ["like", f"%{_TAG}%"]}),
        ("Sales Invoice", {"remarks": ["like", f"%{_TAG}%"]}),
        ("Purchase Invoice", {"remarks": ["like", f"%{_TAG}%"]}),
        ("VAT Ledger Entry", {"source_name": ["like", f"%{_TAG}%"]}),
    ]
    for dt, flt in order:
        for name in frappe.get_all(dt, filters=flt, pluck="name"):
            try:
                d = frappe.get_doc(dt, name)
                if getattr(d, "docstatus", 0) == 1:
                    d.cancel()
                d.flags.ignore_immutable = True
                frappe.delete_doc(dt, name, force=True, ignore_permissions=True)
            except Exception:
                pass
    # Test/smoke VAT Return records (sandbox period keys) collide with the SEC-11 /
    # UX-2B preparer-flow tests via the double-submit guard — force-remove them.
    for name in frappe.get_all("UK MTD VAT Return",
                               filters={"reference_key": ["in", ["18A1", "18A2", "18B1", "18B2"]]},
                               pluck="name"):
        try:
            frappe.db.set_value("UK MTD VAT Return", name, "docstatus", 2)
            frappe.delete_doc("UK MTD VAT Return", name, force=True, ignore_permissions=True)
        except Exception:
            pass
    frappe.db.commit()


def _discover():
    """Yield (module_name, fn_name, callable) for every prove_* in the package."""
    pkg = importlib.import_module(_PKG)
    for mod in pkgutil.iter_modules(pkg.__path__):
        if mod.name in ("run_proofs", "ci_bootstrap") or mod.name.startswith("_"):
            continue
        m = importlib.import_module(f"{_PKG}.{mod.name}")
        for attr in sorted(dir(m)):
            if attr.startswith("prove_") and callable(getattr(m, attr)):
                yield mod.name, attr, getattr(m, attr)


def _discover_test_classes():
    """Every unittest class in the tests package, as a callable returning {test: passed}. They
    need no test-runner bootstrap, and CI never ran them while it only looked for prove_*."""
    pkg = importlib.import_module(_PKG)
    for mod in pkgutil.iter_modules(pkg.__path__):
        m = importlib.import_module(f"{_PKG}.{mod.name}")
        for name, cls in sorted(vars(m).items()):
            if isinstance(cls, type) and issubclass(cls, unittest.TestCase) and cls.__module__ == m.__name__:
                yield mod.name, name, lambda cls=cls: _run_class(cls)


def _run_class(cls):
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(cls)
    names = [t.id().rsplit(".", 1)[-1] for t in suite]
    out = io.StringIO()
    result = unittest.TextTestRunner(stream=out, verbosity=0).run(suite)
    # A skip is not a pass: whatever was not checked is reported as not checked.
    bad = {str(t): why for t, why in result.failures + result.errors + result.skipped}
    if bad:
        print(out.getvalue(), bad, flush=True)
    failed = {k.split(" ")[0] for k in bad}
    res = {n: n not in failed for n in names}
    res["class_ran_clean"] = result.wasSuccessful() and not result.skipped and result.testsRun == len(names)
    return res


def _discover_smoke():
    """Every smoke/verify_* script. They print their own checks and return the totals."""
    pkg = importlib.import_module(_SMOKE)
    for mod in pkgutil.iter_modules(pkg.__path__):
        if mod.name.startswith("_") or mod.name in _NOT_RUN:
            continue
        yield "smoke", mod.name, importlib.import_module(f"{_SMOKE}.{mod.name}").run


def _keeping_vat_settings(fn):
    """The scripts reconfigure the company's VAT Settings; put them back for whatever runs next."""
    from zikpro_uk_vat import cockpit

    name = cockpit._connection()["settings"]
    before = frappe.get_doc(cockpit.VAT_SETTINGS, name).as_dict()
    try:
        return fn()
    finally:
        frappe.db.rollback()
        doc = frappe.get_doc(cockpit.VAT_SETTINGS, name)
        for table in ("vat_accounts", "vat_treatments"):
            doc.set(table, [{k: v for k, v in row.items() if k not in ("name", "creation", "modified")}
                            for row in before[table]])
        doc.vat_accounting_scheme = before["vat_accounting_scheme"]
        doc.save(ignore_permissions=True)
        frappe.db.commit()


def _run_one(fn):
    """Run one proof; return (passed, total, error_or_None). A crash is a failure, and so is a
    proof that checked nothing: 0 of 0 is not a pass."""
    try:
        res = fn()
        if isinstance(res, dict) and set(res) == {"passed", "total"}:  # a smoke script's totals
            passed, total = res["passed"], res["total"]
            err = None if passed == total and total else f"{passed} of {total} checks passed"
            return passed, max(total, 1), err
        if isinstance(res, bool):
            res = {"all_checks_passed": res}
        if not isinstance(res, dict) or not res:
            return 0, 1, "checked nothing (returned no results)"
        passed = sum(1 for v in res.values() if v)
        failed = [k for k, v in res.items() if not v]
        return passed, len(res), (f"failed: {failed}" if failed else None)
    except Exception as e:
        traceback.print_exc()
        return 0, 0, f"EXCEPTION: {e}"
    finally:
        frappe.db.rollback()


def run():
    # NB: do NOT set frappe.flags.in_test — it makes global-search enqueue assert
    # hard instead of logging, which is unrelated to what these proofs verify.
    _purge_residue()
    results = []          # (suite, passed, total, error)
    total_checks = failed_checks = 0

    proofs = list(_discover()) + list(_discover_test_classes())
    proofs += [(m, n, lambda fn=fn: _keeping_vat_settings(fn)) for m, n, fn in _discover_smoke()]
    for mod_name, fn_name, fn in proofs:
        passed, total, err = _run_one(fn)
        results.append((f"{mod_name}.{fn_name}", passed, total, err))
        total_checks += total
        failed_checks += (total - passed) + (1 if err and total == 0 else 0)

    print("\n" + "=" * 66)
    print("  UK MTD VAT — PROOF SUITE")
    print("=" * 66)
    suites_failed = 0
    for label, passed, total, err in results:
        mark = "PASS" if not err else "FAIL"
        if err:
            suites_failed += 1
        print(f"  [{mark}] {label:<44} {passed}/{total}"
              + (f"  {err}" if err else ""))
    for name, why in _NOT_RUN.items():
        print(f"  [NOT RUN] smoke.{name}: {why}")
    print("-" * 66)
    print(f"  {len(results)} proofs · {total_checks - failed_checks}/{total_checks} checks green"
          f" · {suites_failed} suite(s) failed")
    print("=" * 66 + "\n")

    if suites_failed or failed_checks:
        raise SystemExit(1)
    return {"suites": len(results), "checks": total_checks, "green": True}
