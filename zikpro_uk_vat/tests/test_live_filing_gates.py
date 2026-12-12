"""Gates a LIVE filing depends on, each proven the way the product is really entered.

* prove_mfa_recorded_at_login — HMRC's Gov-Client-Multi-Factor header is built from
  `User MFA Timestamp`. It must be written by Frappe's own login dispatch, only for a login
  that confirmed a one-time code, and in UTC.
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
