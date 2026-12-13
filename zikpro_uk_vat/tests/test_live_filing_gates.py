"""Gates a LIVE filing depends on, each proven the way the product is really entered.

* prove_mfa_recorded_at_login — HMRC's Gov-Client-Multi-Factor header is built from
  `User MFA Timestamp`. It must be written by Frappe's own login dispatch, only for a login
  that confirmed a one-time code, and in UTC.
* prove_direct_filing_gates — the one-shot `submit_return` is for a System Manager only, and no
  production filing leaves without a recorded MFA login, whichever path it takes.
* prove_return_refuses_hand_edits — a return's HMRC receipt and approval fields can be written
  by the cockpit only; `read_only` protects the form, not the API.

Nothing here contacts HMRC: the POST is stubbed and the stub records whether it was reached.
"""

import datetime

import frappe

from zikpro_uk_vat import api, cockpit

PREP, APPR, SYSM = "gate_prep@example.com", "gate_appr@example.com", "gate_sysm@example.com"
MFA_ROLE = "VAT Gate Test 2FA"
MFA_STORE = "User MFA Timestamp"
RETURN = "UK MTD VAT Return"
PERIOD = ("99Z1", "2017-04-01", "2017-06-30")
FAKE_RECEIPT = "999999999999"


def _user(email, roles):
	if not frappe.db.exists("User", email):
		frappe.get_doc({"doctype": "User", "email": email, "first_name": email.split("@")[0],
						"send_welcome_email": 0}).insert(ignore_permissions=True)
	doc = frappe.get_doc("User", email)
	have = {r.role for r in doc.roles}
	for role in roles:
		if role not in have:
			doc.append("roles", {"role": role})
	doc.save(ignore_permissions=True)


def _setup():
	frappe.set_user("Administrator")
	if not frappe.db.exists("Role", MFA_ROLE):
		frappe.get_doc({"doctype": "Role", "role_name": MFA_ROLE, "desk_access": 1,
						"two_factor_auth": 1}).insert(ignore_permissions=True)
	_user(PREP, [cockpit.PREPARER_ROLE, MFA_ROLE])
	_user(APPR, [cockpit.APPROVER_ROLE, MFA_ROLE])
	_user(SYSM, ["System Manager", MFA_ROLE])
	frappe.db.delete(MFA_STORE, {"user": ["in", [PREP, APPR, SYSM]]})
	_clean_returns()


def _clean_returns():
	for name in frappe.get_all(RETURN, filters={"reference_key": PERIOD[0]}, pluck="name"):
		frappe.db.set_value(RETURN, name, "docstatus", 0, update_modified=False)
		frappe.delete_doc(RETURN, name, force=True, ignore_permissions=True)


def _set_2fa(on):
	frappe.db.set_single_value("System Settings", "enable_two_factor_auth", int(on))
	frappe.clear_cache()


def _login(user, otp=None):
	"""Fire the login event exactly as Frappe does: LoginManager.run_trigger."""
	from frappe.auth import LoginManager

	manager = LoginManager.__new__(LoginManager)
	manager.user = user
	saved = frappe.local.form_dict
	frappe.local.form_dict = frappe._dict({"cmd": "login", "otp": otp} if otp else {"cmd": "login"})
	try:
		manager.run_trigger("on_login")
	finally:
		frappe.local.form_dict = saved


def _header(user):
	current = frappe.session.user
	frappe.set_user(user)
	try:
		return api.get_mfa_header()
	finally:
		frappe.set_user(current)


def _done(label, res):
	print(f"{label} {sum(map(bool, res.values()))}/{len(res)}: {res}", flush=True)
	return res


def prove_mfa_recorded_at_login():
	res = {}
	before = frappe.db.get_single_value("System Settings", "enable_two_factor_auth")
	_setup()
	try:
		_set_2fa(True)
		_login(SYSM, otp="123456")
		header = _header(SYSM)
		res["code_confirmed_login_fills_the_header"] = header.startswith("type=") and "timestamp=" in header
		stamp = frappe.db.get_value(MFA_STORE, {"user": SYSM}, "last_login")
		now_utc = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)
		# The header labels this value "Z". Site time in the summer would be an hour ahead.
		res["timestamp_is_utc"] = bool(stamp) and abs((now_utc - stamp).total_seconds()) < 120

		# A later login that did not confirm a code must not inherit the earlier one.
		_login(SYSM)
		res["login_without_a_code_clears_it"] = _header(SYSM) == ""

		_set_2fa(False)
		_login(SYSM, otp="123456")  # a code typed while 2FA is off was never checked
		res["unchecked_code_is_not_recorded"] = _header(SYSM) == ""
	finally:
		_set_2fa(before or 0)
		frappe.db.rollback()
	return _done("MFA AT LOGIN", res)


class _Filing:
	"""Connected, open period, complete figures; records whether HMRC would be reached."""

	browser = False

	def __init__(self, production, browser=True):
		self.posted = []
		_Filing.browser = browser
		conn = {**cockpit._connection(), "connected": True, "vrn_mismatch": False, "vrn": "567643603"}
		boxes = {f"box{i}": 0 for i in range(1, 10)}
		self.stubs = {
			"_connection": lambda *a, **k: conn,
			"get_return": lambda period_key: {"ok": True, "filed": False},
			"get_return_figures": lambda *a, **k: {"ok": True, "blocking": False, "boxes": boxes, "warnings": []},
			"_fph_gate": lambda settings: ("valid", "VALID_HEADERS"),
			"_hmrc_production": lambda *a, **k: production,
			"_sandbox_post": self._post,
			"_record_submission": lambda *a, **k: "STUB",
		}

	def _post(self, settings, path, payload):
		self.posted.append(payload)
		raise cockpit.requests.RequestException("stubbed: would have reached HMRC")

	def __enter__(self):
		self.saved = {k: getattr(cockpit, k) for k in self.stubs}
		for k, v in self.stubs.items():
			setattr(cockpit, k, v)
		return self

	def __exit__(self, *exc):
		for k, v in self.saved.items():
			setattr(cockpit, k, v)
		frappe.session.data.pop("client_info", None)
		_Filing.browser = False


def _act_as(user):
	"""Switch user and, as the page does on load, report the browser's details (or not)."""
	frappe.set_user(user)
	if _Filing.browser:
		frappe.session.data["client_info"] = {"screen_width": 1440}


def _direct(user):
	_act_as(user)
	try:
		return cockpit.submit_return(*PERIOD, finalised=True)
	except frappe.PermissionError:
		return {"ok": False, "refused": True}
	finally:
		frappe.set_user("Administrator")


def prove_direct_filing_gates():
	res = {}
	before = frappe.db.get_single_value("System Settings", "enable_two_factor_auth")
	_setup()
	try:
		_set_2fa(True)
		_login(PREP, otp="123456")
		with _Filing(production=False) as f:
			res["preparer_cannot_file_directly"] = bool(_direct(PREP).get("refused")) and not f.posted
		with _Filing(production=False) as f:
			_direct(SYSM)
			res["solo_admin_can_file_in_sandbox"] = len(f.posted) == 1

		with _Filing(production=True) as f:
			out = _direct(SYSM)
			res["production_needs_a_recorded_mfa_login"] = bool(out.get("mfa_required")) and not f.posted
		with _Filing(production=True) as f:
			out = _direct("Administrator")  # a shared account: the filing must name a person
			res["administrator_is_told_to_file_as_a_named_user"] = (
				bool(out.get("mfa_required")) and "named System Manager" in out.get("message", "")
				and not f.posted)
		# Frappe asks Administrator for a code too when the role All has 2FA, which is what turning
		# it on in System Settings does. A confirmed code must not open the gate.
		all_2fa = frappe.db.get_value("Role", "All", "two_factor_auth")
		frappe.db.set_value("Role", "All", "two_factor_auth", 1)
		_login("Administrator", otp="123456")
		with _Filing(production=True) as f:
			out = _direct("Administrator")
			res["administrator_is_refused_even_with_a_code"] = (
				bool(frappe.db.exists(MFA_STORE, {"user": "Administrator"}))
				and bool(out.get("mfa_required")) and not f.posted)
		frappe.db.delete(MFA_STORE, {"user": "Administrator"})
		frappe.db.set_value("Role", "All", "two_factor_auth", all_2fa)
		_login(SYSM, otp="123456")
		with _Filing(production=True) as f:
			_direct(SYSM)
			res["production_files_after_an_mfa_login"] = len(f.posted) == 1
		with _Filing(production=True, browser=False) as f:
			out = _direct(SYSM)
			res["production_waits_for_browser_details"] = bool(out.get("browser_details_missing")) and not f.posted

		# The approver path meets the same gate.
		with _Filing(production=True) as f:
			frappe.set_user(PREP)
			draft = cockpit.prepare_return(*PERIOD)["return_name"]
			_act_as(APPR)
			out = cockpit.approve_and_submit(draft, finalised=True)
			res["approver_needs_a_recorded_mfa_login"] = bool(out.get("mfa_required")) and not f.posted
			_login(APPR, otp="123456")
			cockpit.approve_and_submit(draft, finalised=True)
			res["approver_files_after_an_mfa_login"] = len(f.posted) == 1
	finally:
		frappe.set_user("Administrator")
		_clean_returns()
		_set_2fa(before or 0)
		frappe.db.commit()  # prepare_return commits, so the clean-up must as well
	return _done("DIRECT FILING GATES", res)


def _refused(fn):
	try:
		fn()
		return False
	except frappe.PermissionError:
		return True


def prove_return_refuses_hand_edits():
	from frappe.client import insert, set_value, submit

	res = {}
	_setup()
	try:
		with _Filing(production=False):
			frappe.set_user(PREP)
			draft = cockpit.prepare_return(*PERIOD)["return_name"]
		res["cockpit_can_still_prepare"] = bool(draft)

		res["preparer_cannot_type_a_receipt"] = _refused(
			lambda: set_value(RETURN, draft, "form_bundle_number", FAKE_RECEIPT))
		# The preparer's name is what stops a person approving their own return.
		res["preparer_cannot_reassign_prepared_by"] = _refused(
			lambda: set_value(RETURN, draft, "prepared_by", "Administrator"))
		res["preparer_cannot_change_a_box"] = _refused(
			lambda: set_value(RETURN, draft, "net_vat_due_box5", 12345))
		forged = {"doctype": RETURN, "vrn": "567643603", "reference_key": PERIOD[0],
				  "form_bundle_number": FAKE_RECEIPT, "flags": {"written_by_cockpit": 1}}
		res["preparer_cannot_insert_a_filed_return"] = _refused(lambda: insert(dict(forged)))

		frappe.set_user(APPR)
		res["approver_cannot_type_a_receipt"] = _refused(
			lambda: set_value(RETURN, draft, "form_bundle_number", FAKE_RECEIPT))
		res["approver_cannot_submit_without_hmrc"] = _refused(lambda: submit(frappe.get_doc(RETURN, draft).as_dict()))
		frappe.set_user("Administrator")
		res["nothing_marked_filed"] = not frappe.db.exists(
			RETURN, {"reference_key": PERIOD[0], "form_bundle_number": FAKE_RECEIPT})

		# A save that changes nothing the product owns still works.
		frappe.set_user(PREP)
		res["unchanged_save_passes"] = not _refused(frappe.get_doc(RETURN, draft).save)
	finally:
		frappe.set_user("Administrator")
		_clean_returns()
		frappe.db.commit()  # prepare_return commits, so the clean-up must as well
	return _done("RETURN HAND EDITS", res)
