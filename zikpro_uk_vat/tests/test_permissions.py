"""Access-control tests for the VAT cockpit — run as a NON-Administrator user.

Broadcast B29: the framework disables role checks, permission-query conditions,
workflow self-approval and field masking for Administrator. Every other test in
this app (and 267/270 across the portfolio) runs as Administrator, so no
assertion about who-can-do-what has ever actually been evaluated — the controls
are switched off for the only user the tests use.

These tests de-escalate with frappe.set_user(<non-admin>) and prove that the
_require() gate and the SEC-12 legacy-OAuth neutralisation actually block an
ordinary user. Without this, "the cockpit is permission-gated" is an unverified
claim. Run: bench --site <site> run-tests --module \
  zikpro_uk_vat.tests.test_permissions
"""

import unittest

import frappe

from zikpro_uk_vat import cockpit, security

_TEST_USER = "vat_nonadmin@example.com"


class TestCockpitPermissions(unittest.TestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		# A plain enabled user with NO VAT-relevant role. VAT Settings + the VAT
		# Return grant read/write/submit to System Manager only, so this user must
		# be refused by _require() on every gated endpoint.
		if not frappe.db.exists("User", _TEST_USER):
			user = frappe.get_doc(
				{
					"doctype": "User",
					"email": _TEST_USER,
					"first_name": "VAT",
					"last_name": "NonAdmin",
					"send_welcome_email": 0,
				}
			)
			user.insert(ignore_permissions=True)
		# Ensure they are NOT a System Manager (the only role that can use the cockpit).
		roles = {r.role for r in frappe.get_doc("User", _TEST_USER).roles}
		cls.assertNotInAdmin = "System Manager" not in roles

	def tearDown(self):
		frappe.set_user("Administrator")

	def test_nonadmin_user_is_not_system_manager(self):
		# Guard: if this user somehow had System Manager, every assertion below
		# would pass for the wrong reason (B29's exact trap).
		frappe.set_user(_TEST_USER)
		self.assertNotIn("System Manager", frappe.get_roles())

	def test_read_endpoint_blocked_for_nonadmin(self):
		frappe.set_user(_TEST_USER)
		with self.assertRaises(frappe.PermissionError):
			cockpit.get_dashboard_data()

	def test_write_endpoint_blocked_for_nonadmin(self):
		frappe.set_user(_TEST_USER)
		with self.assertRaises(frappe.PermissionError):
			cockpit.save_settings(billing_contact="hijack@example.com")

	def test_submit_return_blocked_for_nonadmin(self):
		frappe.set_user(_TEST_USER)
		with self.assertRaises(frappe.PermissionError):
			cockpit.submit_return(
				period_key="18A2", from_date="2017-04-01", to_date="2017-06-30"
			)

	def test_require_write_is_stricter_than_read(self):
		# The read/write split must be real: _require('write') has to fail for a
		# user even in contexts where a bare read gate might be looser.
		frappe.set_user(_TEST_USER)
		with self.assertRaises(frappe.PermissionError):
			cockpit._require("write")
		with self.assertRaises(frappe.PermissionError):
			cockpit._require("read")

	def test_sec12_legacy_oauth_refuses_everyone(self):
		# The neutralised legacy endpoints must refuse regardless of who calls —
		# they carried the tokens-in-URL / guest-writable P0s.
		frappe.set_user(_TEST_USER)
		with self.assertRaises(frappe.PermissionError):
			security.disabled_legacy_oauth()

	def test_administrator_can_still_read(self):
		# Sanity/oracle check: the gate is not simply "always throw". A privileged
		# user must pass — otherwise the block tests above prove nothing.
		frappe.set_user("Administrator")
		for ptype in ("read", "write"):
			try:
				cockpit._require(ptype)
			except frappe.PermissionError:
				self.fail(f"Administrator was refused {ptype}")


def prove_b29():
	"""Runnable proof (bench execute) that the gates block a non-admin, for use on
	a dev site where the full test-runner bootstrap collides with demo data.
	Returns a dict of check -> bool; True means the gate behaved correctly."""
	import frappe as _f
	if not _f.db.exists("User", _TEST_USER):
		_f.get_doc({"doctype": "User", "email": _TEST_USER, "first_name": "VAT",
					"last_name": "NonAdmin", "send_welcome_email": 0}).insert(ignore_permissions=True)
		_f.db.commit()
	res = {}

	def _blocked(fn):
		try:
			fn()
			return False
		except _f.PermissionError:
			return True

	_f.set_user(_TEST_USER)
	res["nonadmin_is_not_sysmgr"] = "System Manager" not in _f.get_roles()
	res["read_blocked"] = _blocked(lambda: cockpit.get_dashboard_data())
	res["write_blocked"] = _blocked(lambda: cockpit.save_settings(billing_contact="hijack@x.com"))
	res["submit_blocked"] = _blocked(lambda: cockpit.submit_return("18A2", "2017-04-01", "2017-06-30"))
	res["require_read_blocked"] = _blocked(lambda: cockpit._require("read"))
	res["require_write_blocked"] = _blocked(lambda: cockpit._require("write"))
	res["sec12_refuses"] = _blocked(lambda: security.disabled_legacy_oauth())
	_f.set_user("Administrator")
	res["oracle_admin_allowed"] = not _blocked(lambda: cockpit._require("write"))
	_f.set_user("Administrator")
	passed = sum(1 for v in res.values() if v)
	print(f"B29 PROOF {passed}/{len(res)}: {res}", flush=True)
	return res


def prove_ux2b():
	"""Proof (bench execute) that submit_return REFUSES a return with incomplete
	VAT figures (unmapped accounts) even with a valid declaration, and does not
	file. Restores the mapping afterwards. Returns a dict of check -> bool."""
	import frappe as _f
	from zikpro_uk_vat import cockpit as _c

	sn = _c._connection()["settings"]
	doc = _f.get_doc("VAT Settings", sn)
	saved = [(a.vat_type, a.account, a.description) for a in doc.vat_accounts]
	# Determinism: this proves submit refuses on INCOMPLETE FIGURES, not the live HMRC
	# already-filed guard. Stub get_return so 18A2 reads OPEN and submit_return reaches
	# the blocking-figures check regardless of the sandbox's state for this VRN.
	_orig_get_return = _c.get_return
	_c.get_return = lambda period_key: {"ok": True, "filed": False, "boxes": {}}
	_orig_connection = _c._connection
	_stub_conn = {**_orig_connection(), "connected": True, "vrn_mismatch": False}
	_stub_conn["vrn"] = _stub_conn.get("vrn") or "567643603"
	_c._connection = lambda *a, **k: _stub_conn
	res = {}
	try:
		# 1. clear the account mapping -> figures become blocking
		doc.vat_accounts = []
		doc.save(ignore_permissions=True)
		_f.db.commit()
		fig = _c.get_return_figures("2017-04-01", "2017-06-30")
		res["figures_blocking_when_unmapped"] = fig.get("blocking") is True

		# 2. try to FILE it with a valid declaration -> must refuse, must not file
		out = _c.submit_return("18A2", "2017-04-01", "2017-06-30", finalised=True)
		res["submit_refused"] = out.get("ok") is False
		res["submit_not_filed"] = not out.get("filed") and not out.get("already_filed")
		res["submit_flags_blocking_or_guard"] = bool(out.get("blocking")) or "incomplete" in (out.get("message") or "").lower()
	finally:
		# 3. restore the mapping + the stubbed HMRC check
		_c.get_return = _orig_get_return
		_c._connection = _orig_connection
		doc = _f.get_doc("VAT Settings", sn)
		doc.vat_accounts = []
		for vt, acc, desc in saved:
			doc.append("vat_accounts", {"vat_type": vt, "account": acc, "description": desc})
		doc.save(ignore_permissions=True)
		_f.db.commit()
		res["restored_not_blocking"] = _c.get_return_figures("2017-04-01", "2017-06-30").get("blocking") is False

	passed = sum(1 for v in res.values() if v)
	print(f"UX-2B PROOF {passed}/{len(res)}: {res}", flush=True)
	return res


def prove_sysmgr_access():
	"""Regression proof for the SEC-11 Custom-DocPerm lockout (found on cloud).

	Frappe uses Custom DocPerm EXCLUSIVELY once any exists for a DocType, so adding
	the VAT roles silently stripped System Manager (which lived only in the standard
	.json DocPerm) of all access — every System Manager got 403 from _require. This
	must be proven as a PLAIN System Manager, never Administrator (who bypasses
	permissions and hid the bug — B29). Returns check -> bool."""
	import frappe as _f
	from zikpro_uk_vat import cockpit as _c, install as _i

	SM = "vat_sysmgr@example.com"
	if not _f.db.exists("User", SM):
		_f.get_doc({"doctype": "User", "email": SM, "first_name": "VAT", "last_name": "SysMgr",
					"send_welcome_email": 0, "user_type": "System User"}).insert(ignore_permissions=True)
	u = _f.get_doc("User", SM)
	have = {r.role for r in u.roles}
	for r in ("System Manager",):
		if r not in have:
			u.append("roles", {"role": r})
	# explicitly NOT a VAT role — access must come purely from System Manager.
	u.save(ignore_permissions=True)
	_i.ensure_vat_roles_and_perms()  # self-heal must be idempotent + include SysMgr
	_f.clear_cache()
	_f.db.commit()

	res = {}
	_f.set_user(SM)
	res["sysmgr_not_a_vat_role"] = not {"UK VAT Preparer", "UK VAT Approver"} & set(_f.get_roles())
	res["sysmgr_reads_settings"] = _f.has_permission("VAT Settings", "read")
	res["sysmgr_writes_settings"] = _f.has_permission("VAT Settings", "write")
	res["sysmgr_submits_return"] = _f.has_permission("UK MTD VAT Return", "submit")

	def _passes(fn):
		try:
			fn(); return True
		except _f.PermissionError:
			return False
	res["sysmgr_require_read_passes"] = _passes(lambda: _c._require("read"))
	res["sysmgr_require_write_passes"] = _passes(lambda: _c._require("write"))
	_f.set_user("Administrator")

	passed = sum(1 for v in res.values() if v)
	print(f"SYSMGR-ACCESS PROOF {passed}/{len(res)}: {res}", flush=True)
	return res


def prove_sec11():
	"""Proof (bench execute) of the preparer/approver segregation of duties:
	role gates block the wrong role, and an approver cannot file a return they
	prepared. Does NOT file to HMRC — points the draft at an already-filed period
	so the double-submit guard stops it before any POST. Returns check -> bool."""
	import frappe as _f
	from zikpro_uk_vat import cockpit as _c

	PREP, APPR, BOTH = "vat_prep@example.com", "vat_appr@example.com", "vat_both@example.com"

	def _ensure(email, roles):
		if not _f.db.exists("User", email):
			_f.get_doc({"doctype": "User", "email": email, "first_name": email.split("@")[0],
						"send_welcome_email": 0}).insert(ignore_permissions=True)
		u = _f.get_doc("User", email)
		have = {r.role for r in u.roles}
		for r in roles:
			if r not in have:
				u.append("roles", {"role": r})
		u.save(ignore_permissions=True)

	_ensure(PREP, [_c.PREPARER_ROLE])
	_ensure(APPR, [_c.APPROVER_ROLE])
	_ensure(BOTH, [_c.PREPARER_ROLE, _c.APPROVER_ROLE])
	_f.db.commit()

	res = {}

	def _blocked(fn):
		try:
			out = fn()
			# a returned {"ok": False, ...} is a soft refusal, not a hard perm block
			return isinstance(out, dict) and out.get("ok") is False and "permitted" in str(out).lower()
		except _f.PermissionError:
			return True

	# clean any stale draft for the test period
	for n in _f.get_all("UK MTD VAT Return", filters={"reference_key": ["in", ["18A2", "18A1"]], "docstatus": 0}, pluck="name"):
		_f.delete_doc("UK MTD VAT Return", n, force=True, ignore_permissions=True)
	_f.db.commit()

	# Determinism: this proves the SoD/role gates, NOT live HMRC obligation state.
	# Stub cockpit.get_return so 18A2 is treated as OPEN (prepare succeeds) and 18A1
	# as FILED (step 7's double-submit guard fires) regardless of the sandbox's
	# current state for this VRN — otherwise a period filed in a prior session (e.g.
	# by the smoke harness) makes this test flap.
	_orig_get_return = _c.get_return
	_c.get_return = lambda period_key: {"ok": True, "filed": period_key == "18A1", "boxes": {}}
	# ...and a connected state, so the SoD gates are what's under test — not whether
	# this dev site currently holds a valid HMRC token (the smoke harness deliberately
	# leaves the connection pointing at a throwaway VRN).
	_orig_connection = _c._connection
	_stub_conn = {**_orig_connection(), "connected": True, "vrn_mismatch": False}
	_stub_conn["vrn"] = _stub_conn.get("vrn") or "567643603"
	_c._connection = lambda *a, **k: _stub_conn

	# 1. non-preparer cannot prepare
	_f.set_user(APPR)
	res["nonpreparer_cannot_prepare"] = _blocked(lambda: _c.prepare_return("18A2", "2017-04-01", "2017-06-30"))

	# 2. preparer CAN prepare -> draft awaiting approval, prepared_by = preparer
	_f.set_user(PREP)
	out = _c.prepare_return("18A2", "2017-04-01", "2017-06-30")
	res["preparer_can_prepare"] = out.get("ok") is True
	draft = out.get("return_name")
	res["draft_prepared_by_is_preparer"] = _f.db.get_value("UK MTD VAT Return", draft, "prepared_by") == PREP
	res["draft_awaiting_approval"] = _f.db.get_value("UK MTD VAT Return", draft, "approval_status") == "Awaiting Approval"

	# 3. preparer cannot approve (no approver role)
	res["preparer_cannot_approve"] = _blocked(lambda: _c.approve_and_submit(draft, finalised=True))

	# 4. non-approver (fresh nonadmin) cannot even list pending approvals
	_f.set_user("vat_nonadmin@example.com")
	res["nonapprover_cannot_list"] = _blocked(lambda: _c.list_pending_approvals())

	# 5. approver CAN see the pending draft
	_f.set_user(APPR)
	pend = _c.list_pending_approvals()
	res["approver_sees_pending"] = any(r["name"] == draft for r in pend.get("rows", []))

	# 6. SoD: a user with BOTH roles who PREPARED it cannot approve it
	_f.set_user(BOTH)
	out2 = _c.prepare_return("18A2", "2017-04-01", "2017-06-30")  # re-prepare -> prepared_by = BOTH
	draft2 = out2.get("return_name")
	sod_blocked = False
	try:
		_c.approve_and_submit(draft2, finalised=True)
	except _f.PermissionError as e:
		sod_blocked = "segregation of duties" in str(e).lower()
	res["self_approval_blocked_SoD"] = sod_blocked

	# 7. a DIFFERENT approver passes role+SoD (proven by reaching the double-submit
	#    guard on an already-filed period, NOT by actually filing). Point the draft
	#    at 18A1 (filed on sandbox) so no HMRC POST happens.
	_f.db.set_value("UK MTD VAT Return", draft2, "reference_key", "18A1")
	_f.db.set_value("UK MTD VAT Return", draft2, "prepared_by", PREP)  # prepared by someone else
	_f.db.commit()
	_f.set_user(APPR)
	passed_gates = False
	try:
		out3 = _c.approve_and_submit(draft2, finalised=True)
		# reached beyond role+SoD: either already_filed guard or a connection/HMRC result
		passed_gates = isinstance(out3, dict)
	except _f.PermissionError:
		passed_gates = False
	res["different_approver_passes_gates"] = passed_gates

	# cleanup drafts + restore the stubbed HMRC check
	_c.get_return = _orig_get_return
	_c._connection = _orig_connection
	_f.set_user("Administrator")
	for n in _f.get_all("UK MTD VAT Return", filters={"reference_key": ["in", ["18A2", "18A1"]], "docstatus": 0}, pluck="name"):
		_f.delete_doc("UK MTD VAT Return", n, force=True, ignore_permissions=True)
	_f.db.commit()

	passed = sum(1 for v in res.values() if v)
	print(f"SEC-11 PROOF {passed}/{len(res)}: {res}", flush=True)
	return res


def prove_whitelist_gate():
	"""Every endpoint the Vue cockpit calls via frappe.call MUST be registered in
	frappe.whitelisted, and internal helpers must NOT be. The in-process prove_*
	tests call these functions directly, so they never exercise the whitelist gate —
	a stray/misplaced @frappe.whitelist() (decorator orphaned onto an adjacent helper)
	silently unexposes an endpoint and breaks the cockpit only in a real browser.
	This caught cockpit.get_return_figures losing its decorator during A1-2."""
	import frappe
	from zikpro_uk_vat import cockpit as _c

	res = {}
	endpoints = [
		"get_return_figures", "get_settings", "get_connection_status", "save_settings",
		"get_authorize_url", "get_obligations", "submit_return", "get_return",
		"prepare_return", "calculation_notes", "validate_fraud_headers", "reconcile_period",
		"create_adjustment", "list_adjustments", "run_schedule_generation",
		"confirm_adjustment", "confirm_schedule", "cancel_adjustment", "cancel_schedule",
	]
	for name in endpoints:
		fn = getattr(_c, name, None)
		res[f"exposed:{name}"] = bool(fn) and fn in frappe.whitelisted

	# internal helpers must stay private
	helpers = ["_flat_rate_pct", "_flat_rate_figures", "_cash_basis_figures",
			   "_apply_scheme_change", "_cash_excluded_side", "_require", "post_or_hold", "_confirm", "_remove"]
	for name in helpers:
		fn = getattr(_c, name, None)
		res[f"private:{name}"] = bool(fn) and fn not in frappe.whitelisted

	passed = sum(1 for v in res.values() if v)
	bad = [k for k, v in res.items() if not v]
	print(f"WHITELIST-GATE PROOF {passed}/{len(res)}" + (f" FAILED: {bad}" if bad else ""), flush=True)
	return res


def prove_hmrc_audit_log():
	"""A2-1: every HMRC call writes a MASKED audit record — the bearer token is never
	stored, fraud-prevention headers are recorded by NAME only, and receipt/correlation
	IDs + status are captured. Uses a fake response so no live HMRC call is needed."""
	import time as _t
	import frappe as _f
	from zikpro_uk_vat import cockpit as _c

	LOG = "HMRC Request Log"

	class _Req:
		headers = {"Authorization": "Bearer SUPERSECRETTOKEN123",
				   "Gov-Client-Screens": "width=1600&height=900",
				   "Gov-Client-Timezone": "UTC+00:00", "Gov-Vendor-Version": "x"}

	class _Resp:
		def __init__(self, status, text=""):
			self.status_code = status
			self.headers = {"Receipt-ID": "rcpt-abc", "X-CorrelationId": "corr-123"}
			self.text = text
			self.request = _Req()

	sn = _c._connection()["settings"]
	# clean any prior test rows
	for n in _f.get_all(LOG, filters={"vrn": "123456789"}, pluck="name"):
		_f.delete_doc(LOG, n, force=True, ignore_permissions=True)

	res = {}
	# 1. a successful POST
	_c._log_hmrc_call("POST", "/organisations/vat/123456789/returns", sn, _Resp(201), _t.monotonic())
	# 2. an error GET whose body contains a token-like string -> must be masked
	_c._log_hmrc_call("GET", "/organisations/vat/123456789/obligations", sn,
					  _Resp(403, '{"error":"denied","leak":"Bearer ABCDEF.tok.99"}'), _t.monotonic())
	_f.db.commit()

	rows = _f.get_all(LOG, filters={"vrn": "123456789"},
					  fields=["method", "outcome", "http_status", "fph_headers", "error_summary",
							  "receipt_id", "correlation_id", "endpoint"])
	blob = frappe.as_json(rows)
	res["two_records_written"] = len(rows) == 2
	res["no_token_stored"] = "SUPERSECRETTOKEN123" not in blob
	res["no_authorization_header_logged"] = "Authorization" not in blob
	res["fph_by_name_only"] = any("Gov-Client-Screens" in (r.fph_headers or "") for r in rows)
	res["fph_values_not_stored"] = "width=1600" not in blob
	res["receipt_and_correlation_captured"] = any(r.receipt_id == "rcpt-abc" and r.correlation_id == "corr-123" for r in rows)
	res["success_and_error_outcomes"] = {r.outcome for r in rows} == {"Success", "Error"}
	# error_summary is masked by security.redact_secrets (P3-2): the bearer is replaced by a
	# [REDACTED] marker (not the old literal 'Bearer ***') AND the token value is gone.
	res["error_body_bearer_masked"] = any("[REDACTED]" in (r.error_summary or "") for r in rows) and "Bearer ABCDEF" not in blob

	# 3. immutability: an existing log row cannot be edited
	imm_ok = False
	if rows:
		name = _f.get_all(LOG, filters={"vrn": "123456789"}, pluck="name")[0]
		d = _f.get_doc(LOG, name)
		d.method = "TAMPER"
		try:
			d.save(ignore_permissions=True)
		except _f.ValidationError:
			imm_ok = True
	res["log_is_immutable"] = imm_ok

	for n in _f.get_all(LOG, filters={"vrn": "123456789"}, pluck="name"):
		_f.delete_doc(LOG, n, force=True, ignore_permissions=True)
	_f.db.commit()

	passed = sum(1 for v in res.values() if v)
	print(f"HMRC-AUDIT-LOG PROOF {passed}/{len(res)}: {res}", flush=True)
	return res


def prove_broker_tenant():
	"""Phase 2: the tenant-side broker wiring. With use_broker set, get_authorize_url /
	complete_oauth / _refresh_token route through the broker (MOCKED) — signing each call
	with the tenant's shared_secret — and store the returned tokens locally. Direct mode
	is unaffected. No network / no real broker needed."""
	import hashlib
	import hmac
	import frappe as _f
	from zikpro_uk_vat import cockpit as _c

	sn = _c._connection()["settings"]
	doc = _f.get_doc("VAT Settings", sn)
	saved = {k: doc.get(k) for k in ("use_broker", "broker_url", "broker_tenant_id", "access_token", "refresh_token")}
	SECRET, TID = "tenant-secret-xyz", "tenantX"
	res, calls = {}, []
	orig = _c._broker_call

	def fake_call(broker_url, endpoint, payload):
		calls.append((endpoint, payload))
		base = {"authorize": f"{TID}|{payload.get('nonce')}",
				"exchange": f"{TID}|{payload.get('broker_code')}",
				"refresh": f"{TID}|{payload.get('refresh_token')}"}[endpoint]
		# the fake only succeeds if the tenant signed correctly with SECRET
		if hmac.new(SECRET.encode(), base.encode(), hashlib.sha256).hexdigest() != payload.get("sig"):
			return {"ok": False}
		return {
			"authorize": {"ok": True, "authorize_url": "https://test-api.service.hmrc.gov.uk/oauth/authorize?state=abc"},
			"exchange": {"ok": True, "access_token": "AT-broker", "refresh_token": "RT-broker"},
			"refresh": {"ok": True, "access_token": "AT-refreshed", "refresh_token": "RT-2"},
		}[endpoint]

	try:
		_c._broker_call = fake_call
		_f.db.set_value("VAT Settings", sn, {"use_broker": 1, "broker_url": "https://oauth.zikpro.com",
											 "broker_tenant_id": TID, "access_token": None, "refresh_token": None})
		d = _f.get_doc("VAT Settings", sn); d.broker_shared_secret = SECRET; d.save(ignore_permissions=True)
		_f.db.commit(); _f.clear_cache()

		a = _c.get_authorize_url()
		res["authorize_via_broker"] = bool(a.get("ok")) and "oauth/authorize" in a.get("url", "")
		res["authorize_hmac_signed_ok"] = bool(calls) and calls[-1][0] == "authorize"  # fake returned ok only if sig matched
		nonce = calls[-1][1]["nonce"]

		s2, err = _c.complete_oauth(broker_code="BC-123", nonce=nonce)
		res["complete_via_broker"] = err is None and s2 == sn
		res["tokens_stored_locally"] = _f.get_doc("VAT Settings", sn).get_password("access_token") == "AT-broker"

		res["refresh_via_broker"] = _c._refresh_token(sn) and \
			_f.get_doc("VAT Settings", sn).get_password("access_token") == "AT-refreshed"

		s3, err3 = _c.complete_oauth(broker_code="BC-x", nonce="wrong-nonce")
		res["bad_nonce_rejected"] = s3 is None and bool(err3)

		_f.db.set_value("VAT Settings", sn, "use_broker", 0); _f.clear_cache()
		res["direct_mode_when_off"] = _c._broker_settings(sn) is None
	finally:
		_c._broker_call = orig
		d = _f.get_doc("VAT Settings", sn)
		for k, v in saved.items():
			d.set(k, v)
		d.save(ignore_permissions=True); _f.db.commit(); _f.clear_cache()

	passed = sum(1 for v in res.values() if v)
	print(f"BROKER-TENANT PROOF {passed}/{len(res)}: {res}", flush=True)
	return res


def prove_broker_environment_backfill():
	"""Env-refactor step 2 backfill: the patch stamps `broker_environment` on
	already-registered tenants (broker_tenant_id set, field blank) with their
	current effective environment, leaves an already-set value alone, and never
	touches a non-broker site. Proves the migration to step-4 branch-equalisation
	can't strand a pre-existing tenant."""
	import frappe as _f
	from zikpro_uk_vat import cockpit as _c
	from zikpro_uk_vat.patches.v1_0 import backfill_broker_environment as _bf

	sn = _c._connection()["settings"]
	doc = _f.get_doc("VAT Settings", sn)
	saved = {k: doc.get(k) for k in ("broker_tenant_id", "broker_environment")}
	res = {}

	def _set(tenant_id, env):
		_f.db.set_value("VAT Settings", sn, {"broker_tenant_id": tenant_id, "broker_environment": env})
		_f.db.commit(); _f.clear_cache()

	try:
		# The effective environment while the field is BLANK (config/branch fallback) —
		# what the backfill must write. Compute it before the field is populated.
		_set("tenantBF", "")
		default_env = _c._hmrc_environment(sn).lower()      # 'production' | 'sandbox'
		opposite = "sandbox" if default_env == "production" else "production"

		# A) registered tenant, blank field -> stamped with the effective environment.
		_bf.execute()
		res["blank_registered_stamped"] = \
			_f.db.get_value("VAT Settings", sn, "broker_environment") == default_env

		# B) already set to the OPPOSITE of the default -> patch must NOT clobber it
		# (idempotency proven against a value the patch would otherwise write differently,
		# per "a state-unchanged test must start from a value the code could change").
		_set("tenantBF", opposite)
		_bf.execute()
		res["existing_value_preserved"] = \
			_f.db.get_value("VAT Settings", sn, "broker_environment") == opposite

		# C) non-broker site (no tenant id) -> field left blank.
		_set(None, "")
		_bf.execute()
		res["non_broker_left_blank"] = \
			not _f.db.get_value("VAT Settings", sn, "broker_environment")
	finally:
		_f.db.set_value("VAT Settings", sn, saved)
		_f.db.commit(); _f.clear_cache()

	passed = sum(1 for v in res.values() if v)
	print(f"BROKER-ENV-BACKFILL PROOF {passed}/{len(res)}: {res}", flush=True)
	return res


def prove_environment_guards():
	"""Env-refactor step 5: (1) token<->broker pairing FAILS SAFE — a company already registered
	for one environment is never silently re-registered into another; (2) the coherence guard +
	daily scheduled job detect a site-config override that contradicts the token environment
	(a silent production->test-service downgrade). B175: the scheduled job is called here."""
	import frappe as _f
	from zikpro_uk_vat import cockpit as _c

	sn = _c._connection()["settings"]
	doc = _f.get_doc("VAT Settings", sn)
	saved = {k: doc.get(k) for k in ("use_broker", "broker_tenant_id", "broker_environment")}
	saved_token = _f.get_doc("VAT Settings", sn).get_password("broker_signup_token", raise_exception=False)
	orig_call = _c._broker_call
	orig_sandbox = _f.conf.get("hmrc_sandbox")
	res = {}

	def fake_reg(broker_url, endpoint, payload):
		# The broker reports this connection is SANDBOX.
		return {"ok": True, "already_registered": False, "tenant_id": "tenantENV",
				"shared_secret": "s" * 30, "broker_url": broker_url, "environment": "sandbox"}

	try:
		# (1) PAIRING FAIL-SAFE. Company is PRODUCTION with its tenant id cleared (a half-finished
		# switch), a signup token present so registration proceeds, broker returns SANDBOX.
		d = _f.get_doc("VAT Settings", sn)
		d.use_broker = 0; d.broker_tenant_id = None; d.broker_environment = "production"
		d.broker_signup_token = "tok-env-guard"
		d.save(ignore_permissions=True); _f.db.commit(); _f.clear_cache()

		_c._broker_call = fake_reg
		try:
			_c._ensure_broker_registration(sn, company=d.company)
			res["silent_downgrade_refused"] = False
		except _f.ValidationError:
			res["silent_downgrade_refused"] = True
		_c._broker_call = orig_call
		# the refused attempt must not have moved the company off production
		res["env_unchanged_after_refusal"] = \
			_f.db.get_value("VAT Settings", sn, "broker_environment") == "production"

		# (2) COHERENCE GUARD. production token, NO config override -> coherent.
		_f.conf.hmrc_sandbox = 0
		_f.db.set_value("VAT Settings", sn, "broker_environment", "production")
		coherent, msg = _c._environment_coherence(sn)
		res["coherent_when_no_override"] = coherent is True and msg is None

		# production token + site config forcing SANDBOX -> incoherent, message names both envs.
		_f.conf.hmrc_sandbox = 1
		bad_coherent, bad_msg = _c._environment_coherence(sn)
		res["incoherent_detected"] = bad_coherent is False and bool(bad_msg) \
			and "production" in bad_msg and "sandbox" in bad_msg
		# the daily scheduled job flags it (call the job — B175).
		res["daily_job_flags_it"] = _c.flag_environment_incoherence() >= 1
	finally:
		_c._broker_call = orig_call
		_f.conf.hmrc_sandbox = orig_sandbox
		d = _f.get_doc("VAT Settings", sn)
		for k, v in saved.items():
			d.set(k, v)
		d.broker_signup_token = saved_token or None
		d.save(ignore_permissions=True); _f.db.commit(); _f.clear_cache()
		for n in _f.get_all("Error Log", filters={"method": "VAT environment mismatch"}, pluck="name"):
			_f.delete_doc("Error Log", n, force=True, ignore_permissions=True)
		_f.db.commit()

	passed = sum(1 for v in res.values() if v)
	print(f"ENV-GUARDS PROOF {passed}/{len(res)}: {res}", flush=True)
	return res


def prove_get_sandbox_access():
	"""#4/G1: get_sandbox_access provisions via the sandbox broker (create_sandbox_tenant MOCKED),
	stores the returned signup token, points the site at the sandbox broker in sandbox mode, returns
	the test credentials to display, and REFUSES when the company is already on production (never
	replace a live connection with a sandbox)."""
	import frappe as _f
	from zikpro_uk_vat import cockpit as _c

	sn = _c._connection()["settings"]
	doc = _f.get_doc("VAT Settings", sn)
	saved = {k: doc.get(k) for k in ("use_broker", "broker_url", "broker_tenant_id", "broker_environment")}
	saved_tok = _f.get_doc("VAT Settings", sn).get_password("broker_signup_token", raise_exception=False)
	orig_call = _c._broker_call
	res = {}
	FAKE = {"ok": True, "signup_token": "zkp_sandbox_tok", "vrn": "666000000",
			"gateway_user_id": "sbuser", "gateway_password": "sbpass", "environment": "sandbox",
			"broker_url": _c._sandbox_broker_url(), "tenant_id": "tenantSB", "shared_secret": "s" * 40}
	try:
		# Start unregistered (broker mode off) so the production guard does not block the happy
		# path and the record stays valid when get_sandbox_access saves (B49).
		_f.db.set_value("VAT Settings", sn, {"broker_environment": None, "broker_tenant_id": None, "use_broker": 0})
		_f.clear_cache()
		_c._broker_call = lambda url, ep, payload: dict(FAKE) if ep == "create_sandbox_tenant" else {}

		r = _c.get_sandbox_access()
		res["ok"] = r.get("ok") is True
		res["returns_vrn"] = r.get("vrn") == "666000000"
		res["returns_gateway"] = r.get("gateway_user_id") == "sbuser" and r.get("gateway_password") == "sbpass"
		res["token_stored"] = _f.get_doc("VAT Settings", sn).get_password("broker_signup_token") == "zkp_sandbox_tok"
		res["env_sandbox"] = _f.db.get_value("VAT Settings", sn, "broker_environment") == "sandbox"
		res["broker_url_sandbox"] = _f.db.get_value("VAT Settings", sn, "broker_url") == _c._sandbox_broker_url()
		# The self-serve endpoint returns a complete connection, so use_broker is flipped on with the
		# tenant id + secret stored -> Connect goes straight to authorize (no self_register dead-end).
		res["connection_complete"] = _f.db.get_value("VAT Settings", sn, "use_broker") == 1 \
			and _f.db.get_value("VAT Settings", sn, "broker_tenant_id") == "tenantSB" \
			and _f.get_doc("VAT Settings", sn).get_password("broker_shared_secret") == "s" * 40

		# PRODUCTION company -> refused; the live connection is never replaced by a sandbox.
		_f.db.set_value("VAT Settings", sn, "broker_environment", "production")
		_f.clear_cache()
		r2 = _c.get_sandbox_access()
		res["production_refused"] = r2.get("ok") is False and "PRODUCTION" in (r2.get("message") or "")
	finally:
		_c._broker_call = orig_call
		d = _f.get_doc("VAT Settings", sn)
		for k, v in saved.items():
			d.set(k, v)
		d.broker_signup_token = saved_tok or None
		d.save(ignore_permissions=True)
		_f.db.commit()
		_f.clear_cache()

	passed = sum(1 for v in res.values() if v)
	print(f"GET-SANDBOX-ACCESS PROOF {passed}/{len(res)}: {res}", flush=True)
	return res


def prove_readiness():
	"""#4: the Connect readiness panel (guide-before-the-choice). get_connection_status returns a
	`readiness` list; assert the decidable rows and the public-host logic that a live filing needs
	(production on localhost = bad; sandbox on localhost = warn; public host = ok)."""
	import frappe as _f
	from zikpro_uk_vat import cockpit as _c

	res = {}
	conn = _c.get_connection_status()
	rows = {r["key"]: r for r in conn.get("readiness", [])}
	res["has_all_rows"] = {"connection", "environment", "host", "fph"}.issubset(rows.keys())
	res["env_row"] = rows.get("environment", {}).get("status") in ("ok", "warn")

	# Local names and private addresses are not public: the site tells its user so beforehand.
	orig_url = _f.utils.get_url
	expected = {
		"http://localhost:8000": False, "http://127.0.0.1:8000": False, "http://[::1]:8000": False,
		"http://0.0.0.0": False, "http://site1.local:8000": False, "http://trial.test:8000": False,
		"http://vat.localhost": False, "http://erp:8000": False, "http://10.1.2.3": False,
		"http://172.16.4.5:8000": False, "http://192.168.1.20": False,
		"https://ziktax.frappe.cloud": True, "https://erp.local-foods.co.uk": True,
		"https://erp.testing.co.uk": True, "https://8.8.8.8": True,
	}
	try:
		wrong = []
		for url, public in expected.items():
			_f.utils.get_url = lambda *a, _url=url, **k: _url
			if _c._is_public_host() is not public:
				wrong.append(url)
	finally:
		_f.utils.get_url = orig_url
	print("public-host check wrong for:", wrong, flush=True)
	res["local_and_public_hosts_told_apart"] = not wrong

	orig_pub, orig_prod = _c._is_public_host, _c._hmrc_production
	try:
		_c._is_public_host = lambda: False  # simulate localhost
		hs = {r["key"]: r for r in _c._readiness({"environment": "Sandbox", "can_connect": True})}
		res["sandbox_localhost_warn"] = hs["host"]["status"] == "warn"
		hp = {r["key"]: r for r in _c._readiness({"environment": "Production", "connected": True})}
		res["prod_localhost_bad"] = hp["host"]["status"] == "bad"
		_c._is_public_host = lambda: True  # simulate a public host
		hpub = {r["key"]: r for r in _c._readiness({"environment": "Production", "connected": True})}
		res["public_host_ok"] = hpub["host"]["status"] == "ok"

		# What stops this user filing live is said here, before the button, not only after it.
		_c._hmrc_production = lambda *a, **k: True
		live = {r["key"]: r for r in _c._readiness({"environment": "Production", "connected": True})}
		res["live_login_blocker_shown"] = (
			live["login"]["status"] == "bad" and "named System Manager" in live["login"]["detail"])
		res["live_browser_row_shown"] = "browser" in live
		res["sandbox_has_no_live_rows"] = "login" not in hs
	finally:
		_c._is_public_host = orig_pub
		_c._hmrc_production = orig_prod

	passed = sum(1 for v in res.values() if v)
	print(f"READINESS PROOF {passed}/{len(res)}: {res}", flush=True)
	return res


def prove_notification_email():
	"""#7: VAT Settings captures a notification_email (Email-validated) — the address ZikPro uses
	for token / deprecation / FPH notices. A valid address saves; an invalid one is refused."""
	import frappe as _f
	from zikpro_uk_vat import cockpit as _c

	sn = _c._connection()["settings"]
	saved = _f.db.get_value("VAT Settings", sn, "notification_email")
	res = {}
	try:
		d = _f.get_doc("VAT Settings", sn)
		d.notification_email = "vat.notices@example.com"
		d.save(ignore_permissions=True)
		res["valid_saved"] = _f.db.get_value("VAT Settings", sn, "notification_email") == "vat.notices@example.com"

		d2 = _f.get_doc("VAT Settings", sn)
		d2.notification_email = "not-an-email"
		try:
			d2.save(ignore_permissions=True)
			res["invalid_refused"] = False
		except _f.ValidationError:
			res["invalid_refused"] = True
	finally:
		d = _f.get_doc("VAT Settings", sn)
		d.notification_email = saved or None
		d.save(ignore_permissions=True)
		_f.db.commit()

	passed = sum(1 for v in res.values() if v)
	print(f"NOTIFICATION-EMAIL PROOF {passed}/{len(res)}: {res}", flush=True)
	return res


def prove_filed_environment():
	"""#19/BS2: a filed return is tagged with the environment it was filed against (shared by both
	filing paths via _apply_receipt), and the backfill marks pre-tag filings 'Unknown' so History
	never mislabels a sandbox test return as live."""
	import frappe as _f
	from zikpro_uk_vat import cockpit as _c
	from zikpro_uk_vat.patches.v1_0 import backfill_filed_environment as _bf

	conn = _c._connection()
	sn, company = conn["settings"], conn["company"]
	res = {}

	# 1. _apply_receipt stamps the current environment (in-memory; no filing needed).
	doc = _f.new_doc("UK MTD VAT Return")
	doc.company = company
	_c._apply_receipt(doc, {"formBundleNumber": "ENVTEST-BUNDLE"})
	res["stamped_at_filing"] = doc.filed_environment == _c._hmrc_environment(sn)

	# 2. backfill: a filed record (has a bundle) with a blank tag -> Unknown.
	d = _f.new_doc("UK MTD VAT Return")
	d.company = company
	d.reference_key = "ENVTEST-BACKFILL-K"
	d.form_bundle_number = "ENVTEST-BACKFILL-B"
	d.flags.ignore_mandatory = True
	d.flags.written_by_cockpit = True
	d.insert(ignore_permissions=True)
	_f.db.set_value("UK MTD VAT Return", d.name, "filed_environment", None, update_modified=False)
	_f.db.commit()
	try:
		_bf.execute()
		res["backfill_unknown"] = _f.db.get_value("UK MTD VAT Return", d.name, "filed_environment") == "Unknown"
	finally:
		_f.delete_doc("UK MTD VAT Return", d.name, force=True, ignore_permissions=True)
		_f.db.commit()

	passed = sum(1 for v in res.values() if v)
	print(f"FILED-ENVIRONMENT PROOF {passed}/{len(res)}: {res}", flush=True)
	return res


def prove_verify_grant():
	"""P1: Connect verifies HMRC actually granted access for the company's VRN. A stale-session grant
	(HMRC 403 CLIENT_OR_AGENT_NOT_AUTHORISED) is caught at Connect — actionable incognito message —
	instead of a false green 'Connected' that fails on the first real call. A valid grant (200/404)
	passes; a non-auth error or a transient failure does NOT block (fail-open)."""
	import requests
	import frappe as _f
	from zikpro_uk_vat import cockpit as _c

	sn = _c._connection()["settings"]
	company = _f.db.get_value("VAT Settings", sn, "company")
	saved_vrn = _f.db.get_value("Company", company, "uk_vat_registration_number")
	orig = _c._sandbox_get
	res = {}

	class _R:
		def __init__(self, code, body=None):
			self.status_code, self._b, self.text = code, (body or {}), str(body or {})

		def json(self):
			return self._b

	def _boom(*a, **k):
		raise requests.RequestException("hmrc down")

	try:
		_f.db.set_value("Company", company, "uk_vat_registration_number", "999999999")
		# provably wrong grant -> message names the VRN and tells the user to use incognito
		_c._sandbox_get = lambda *a, **k: _R(403, {"code": "CLIENT_OR_AGENT_NOT_AUTHORISED"})
		m = _c._verify_grant(sn)
		res["auth_error_flagged"] = bool(m) and "999999999" in m and "INCOGNITO" in m.upper()
		# valid grant (200) / no obligations (404) -> no block
		_c._sandbox_get = lambda *a, **k: _R(200, {"obligations": []})
		res["valid_grant_ok"] = _c._verify_grant(sn) is None
		_c._sandbox_get = lambda *a, **k: _R(404, {})
		res["no_obligations_ok"] = _c._verify_grant(sn) is None
		# a non-auth HMRC error is NOT a proven mismatch -> fail-open
		_c._sandbox_get = lambda *a, **k: _R(500, {"code": "SERVER_ERROR"})
		res["other_error_no_block"] = _c._verify_grant(sn) is None
		# HMRC unreachable -> fail-open (never strand a possibly-valid connection)
		_c._sandbox_get = _boom
		res["transient_no_block"] = _c._verify_grant(sn) is None
	finally:
		_c._sandbox_get = orig
		_f.db.set_value("Company", company, "uk_vat_registration_number", saved_vrn)
		_f.db.commit()

	passed = sum(1 for v in res.values() if v)
	print(f"VERIFY-GRANT PROOF {passed}/{len(res)}: {res}", flush=True)
	return res
