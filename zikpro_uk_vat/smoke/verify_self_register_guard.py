"""Proof: _ensure_broker_registration guard branches (no network).

Marketplace one-click self-register must NOT fire when it shouldn't:
  - a site already in broker mode (has tenant) -> left alone, returns True
  - a site running its own direct HMRC creds (client_id set) -> respected, returns False
  - no settings -> False
The actual open-registration network path is validated by the cloud E2E, not here.

    bench --site erpnext.zikpro.local execute zikpro_uk_vat.smoke.verify_self_register_guard.run
"""

import frappe

from zikpro_uk_vat import cockpit as ck

_SN = "__selfreg_guard_settings__"


def _mk_settings(**vals):
	if frappe.db.exists("VAT Settings", _SN):
		frappe.delete_doc("VAT Settings", _SN, force=True, ignore_permissions=True)
	# VAT Settings is named by its company, so the throwaway record needs a throwaway company.
	if not frappe.db.exists("Company", _SN):
		frappe.get_doc({"doctype": "Company", "name": _SN, "company_name": _SN, "abbr": "ZZSRG",
						"default_currency": "GBP", "country": "United Kingdom"}).db_insert()
	d = frappe.new_doc("VAT Settings")
	d.company = _SN
	d.billing_contact = "ci@example.com"  # mandatory; a later doc.save() must not trip on it
	for k, v in vals.items():
		setattr(d, k, v)
	d.flags.ignore_mandatory = True
	d.flags.ignore_validate = True
	d.insert(ignore_permissions=True, ignore_if_duplicate=True)
	frappe.db.commit()  # nosemgrep: frappe-manual-commit -- dev smoke/verify harness run via `bench execute` (never a request path, not shipped runtime); bench-execute does not auto-commit, so fixtures/results must be committed to be readable
	return d.name


def run():
	results = []

	def check(label, cond):
		results.append(bool(cond))
		print(f"[{'PASS' if cond else 'FAIL'}] {label}", flush=True)

	# 0. no settings -> False, no call
	check("no settings -> False", ck._ensure_broker_registration(None) is False)

	# 1. already a broker tenant -> True, and never calls the broker
	called = {"n": 0}
	orig = ck._broker_call
	ck._broker_call = lambda *a, **k: called.__setitem__("n", called["n"] + 1) or {}
	try:
		sn = _mk_settings(use_broker=1, broker_tenant_id="existing-tid", broker_url="https://x")
		r = ck._ensure_broker_registration(sn)
		check("already-registered -> True", r is True)
		check("already-registered -> no broker call", called["n"] == 0)

		# 2. A1 GATE: no signup token -> False, and NEVER calls the broker (free ≠ anonymous)
		called["n"] = 0
		sn = _mk_settings()
		r = ck._ensure_broker_registration(sn)
		check("no signup token -> False (A1 gate)", r is False)
		check("no signup token -> no broker call", called["n"] == 0)

		# 3. with a signup token, broker returning already_registered -> False (can't recover secret)
		called["n"] = 0
		ck._broker_call = lambda *a, **k: {"ok": True, "already_registered": True, "tenant_id": "t1"}
		sn = _mk_settings(broker_signup_token="tok-123")
		r = ck._ensure_broker_registration(sn, company="C", vrn="123")
		check("token + already_registered -> False", r is False)

		# 3b. the same reply, but another company on this site holds that broker record: share it.
		holder = ck._connection()["settings"]
		before = frappe.db.get_value("VAT Settings", holder, ["use_broker", "broker_tenant_id", "broker_url"], as_dict=True)
		secret_before = ck._safe_password(frappe.get_doc("VAT Settings", holder), "broker_shared_secret")

		def _hold(**vals):
			d = frappe.get_doc("VAT Settings", holder)
			d.update(vals)
			d.flags.clear_stored_secrets = True
			d.flags.ignore_mandatory = True
			d.save(ignore_permissions=True)

		def _secret(name):
			return ck._safe_password(frappe.get_doc("VAT Settings", name), "broker_shared_secret")

		try:
			_hold(use_broker=1, broker_tenant_id="t1", broker_url="https://broker.test", broker_shared_secret="first-secret")
			for label, url, shared in (("same broker", "https://broker.test", True), ("another broker", "https://other.test", False)):
				sn = _mk_settings(broker_signup_token="tok-123", broker_url=url)
				r = ck._ensure_broker_registration(sn, company="C")
				tid = frappe.db.get_value("VAT Settings", sn, "broker_tenant_id")
				check(f"second company, {label} -> {'shares the record' if shared else 'left alone'}",
					  (r, tid, _secret(sn)) == ((True, "t1", "first-secret") if shared else (False, None, None)))
			sn = _mk_settings(broker_url="https://broker.test")
			check("second company without a token -> still refused (A1 gate)", ck._ensure_broker_registration(sn) is False)

			# A new sandbox account replaces the site's secret at the broker, so both companies need it.
			sn = _mk_settings(use_broker=1, broker_tenant_id="t1", broker_url="https://broker.test", broker_shared_secret="first-secret")
			ck._share_new_site_secret(holder, "t1", "second-secret")
			check("a new site secret reaches the other company", _secret(sn) == "second-secret")
			check("and only companies using that record", _secret(holder) == "first-secret")
		finally:
			_hold(use_broker=before.use_broker, broker_tenant_id=before.broker_tenant_id, broker_url=before.broker_url,
				  broker_shared_secret=secret_before)

		# 4. with a signup token, broker returns a fresh tenant -> flips to broker mode
		called["n"] = 0
		def _fresh(*a, **k):
			called["n"] += 1
			return {"ok": True, "already_registered": False, "tenant_id": "t9",
					"shared_secret": "sec9", "broker_url": "https://oauth.ziktax.com"}
		ck._broker_call = _fresh
		sn = _mk_settings(broker_signup_token="tok-123")
		r = ck._ensure_broker_registration(sn, company="C", vrn="123")
		check("token + fresh tenant -> True (broker mode)", r is True)
		check("token path -> broker WAS called", called["n"] >= 1)
	finally:
		ck._broker_call = orig
		if frappe.db.exists("VAT Settings", _SN):
			frappe.delete_doc("VAT Settings", _SN, force=True, ignore_permissions=True)
			frappe.db.delete("Company", {"name": _SN})
			frappe.db.commit()  # nosemgrep: frappe-manual-commit -- dev smoke/verify harness run via `bench execute` (never a request path, not shipped runtime); bench-execute does not auto-commit, so fixtures/results must be committed to be readable

	passed = sum(1 for r in results if r)
	print(f"SELF-REGISTER GUARD {passed}/{len(results)}", flush=True)
	return {"passed": passed, "total": len(results)}
