"""A sign-in HMRC no longer accepts must say so and be replaceable.

The Dashboard told the user to reconnect on the Connect tab. That tab judged by the stored token
alone, so it still said "Connected" and offered no way to connect.

* prove_expired_sign_in_is_shown      refused and not renewed -> shown as expired; the next good call clears it
* prove_a_broker_refusal_is_not_an_outage   "does not know this site" is not "try again in a moment"
* prove_connect_tab_always_offers_a_way_back   the buttons do not disappear while a token is stored
* prove_a_failed_connect_says_why     the reason HMRC gave reaches the Connect tab
"""

import re
from contextlib import contextmanager
from pathlib import Path

import frappe

from zikpro_uk_vat import cockpit


class _Response:
	def __init__(self, status, body):
		self.status_code = status
		self._body = body
		self.headers = {}
		self.request = None
		self.text = frappe.as_json(body)

	def json(self):
		return self._body


EXPIRED = _Response(401, {"code": "INVALID_CREDENTIALS", "message": "Invalid Authentication information provided"})
GOOD = _Response(200, {"obligations": []})


def _done(label, res):
	print(f"{label} {sum(1 for v in res.values() if v)}/{len(res)}: {res}", flush=True)
	return res


@contextmanager
def _hmrc(answer, renews):
	"""HMRC gives `answer`; the broker renews the sign-in or not. A stored token on this company."""
	connection = cockpit._connection()
	settings, company = connection["settings"], connection["company"]
	fields = ["access_token", "authorised_vrn"]
	saved = frappe.db.get_value("VAT Settings", settings, fields, as_dict=True)
	saved_calls = (cockpit.requests.request, cockpit._refresh_token, cockpit._auth_headers, cockpit._throttle)
	frappe.db.set_value("VAT Settings", settings, {"access_token": "*****", "authorised_vrn": None})
	frappe.db.set_value("Company", company, "uk_vat_registration_number", "999999999")
	cockpit.requests.request = lambda *a, **k: answer
	cockpit._refresh_token = lambda *a, **k: renews
	cockpit._auth_headers = lambda *a, **k: {}
	cockpit._throttle = lambda: None
	try:
		yield settings
	finally:
		(cockpit.requests.request, cockpit._refresh_token, cockpit._auth_headers, cockpit._throttle) = saved_calls
		frappe.db.set_value("VAT Settings", settings, saved)
		frappe.db.set_value("Company", company, "uk_vat_registration_number", connection["vrn"])


def _connection_row(status):
	return next(r for r in status["readiness"] if r["key"] == "connection")


def prove_expired_sign_in_is_shown():
	res = {}
	with _hmrc(GOOD, renews=False) as settings:
		key = cockpit._sign_in_expired_key(settings)
		try:
			frappe.cache().delete_value(key)
			status = cockpit.get_connection_status()
			res["connected_before"] = status["state"] == "Connected" and not status["sign_in_expired"]
			cockpit._sandbox_get(settings, "/organisations/vat/1/obligations")
			res["a_good_call_leaves_it_connected"] = not cockpit.get_connection_status()["sign_in_expired"]

			cockpit.requests.request = lambda *a, **k: EXPIRED
			answer = cockpit.get_obligations()
			res["dashboard_is_told"] = answer.get("auth_error") is True
			status = cockpit.get_connection_status()
			res["connect_tab_says_expired"] = status["sign_in_expired"] and status["state"] == "Sign-in expired"
			res["readiness_is_not_ok"] = _connection_row(status)["status"] == "bad"
			res["dashboard_status_says_expired"] = cockpit.get_dashboard_data()["sign_in_expired"] is True

			cockpit.requests.request = lambda *a, **k: GOOD
			cockpit._sandbox_get(settings, "/organisations/vat/1/obligations")
			res["next_good_call_clears_it"] = cockpit.get_connection_status()["state"] == "Connected"
		finally:
			frappe.cache().delete_value(key)
	return _done("SIGN-IN EXPIRED PROOF", res)


def prove_a_broker_refusal_is_not_an_outage():
	res = {}
	saved = (cockpit.requests.post, cockpit._broker_settings, cockpit._ensure_broker_registration,
			 cockpit._hmrc_environment)
	cockpit._broker_settings = lambda *a, **k: ("https://broker.example.com", "tenant", "secret")
	cockpit._ensure_broker_registration = lambda *a, **k: None
	try:
		for status, environment, label, words in (
			(403, "Sandbox", "test_broker_refuses", "Get sandbox access"),
			(403, "Production", "live_broker_refuses", "did not accept this site"),
			(502, "Sandbox", "broker_is_down", "Couldn't reach"),
		):
			cockpit.requests.post = lambda *a, s=status, **k: _Response(s, {})
			cockpit._hmrc_environment = lambda *a, e=environment, **k: e
			out = cockpit.get_authorize_url()
			res[label] = out["ok"] is False and words in out["message"]
	finally:
		(cockpit.requests.post, cockpit._broker_settings, cockpit._ensure_broker_registration,
		 cockpit._hmrc_environment) = saved
	return _done("BROKER REFUSAL PROOF", res)


def prove_connect_tab_always_offers_a_way_back():
	source = (Path(cockpit.__file__).parent / "public/js/vat_cockpit.bundle.js").read_text()
	res = {}
	for label, handler in (("connect", "startConnect"), ("sandbox", "getSandbox")):
		found = re.findall(r"<button([^>]*)@click=\"%s\"" % handler, source)
		res[f"{label}_button_exists"] = len(found) == 1
		res[f"{label}_button_has_no_condition"] = bool(found) and "v-if" not in found[0]
	res["nothing_is_hidden_because_a_token_is_stored"] = not re.search(r'v-if="[^"]*!conn\.connected', source)
	return _done("CONNECT TAB PROOF", res)


def prove_a_failed_connect_says_why():
	"""HMRC refused the sign-in for this VAT number; the tab only said "please try again"."""
	from zikpro_uk_vat.www import oauth_callback

	refused = "HMRC did not authorise this sign-in for VAT number 999999999."
	res = {}
	saved = (cockpit.complete_oauth, dict(frappe.local.form_dict))
	frappe.local.form_dict.update({"broker_code": "x", "nonce": "y"})
	frappe.local.form_dict.pop("error", None)
	mine, state = cockpit._connection()["settings"], f"{cockpit._OAUTH_STATE_PREFIX}y"
	frappe.cache().set_value(state, mine, expires_in_sec=60)
	try:
		for label, answer, status in (
			("refused", (None, refused), "connect=error"),
			("accepted", (mine, None), "connect=success"),
		):
			cockpit.complete_oauth = lambda *a, out=answer, **k: out
			try:
				oauth_callback.get_context(frappe._dict())
			except frappe.Redirect:
				pass
			res[f"{label}_returns_to_the_tab"] = status in (frappe.local.flags.redirect_location or "")
			res[f"{label}_reason"] = cockpit.get_connection_status()["connect_error"] == answer[1]
			# each company signs in on its own, so one company's refusal says nothing about another
			res[f"{label}_is_about_this_company_only"] = not frappe.cache().get_value(
				cockpit.connect_error_key("Another Company"))
			res[f"{label}_opens_the_company_that_signed_in"] = "&company=" in frappe.local.flags.redirect_location
	finally:
		cockpit.complete_oauth = saved[0]
		frappe.local.form_dict.clear()
		frappe.local.form_dict.update(saved[1])
		frappe.local.flags.redirect_location = None
		frappe.cache().delete_value(cockpit.connect_error_key(mine))
		frappe.cache().delete_value(state)
	source = (Path(cockpit.__file__).parent / "public/js/vat_cockpit.bundle.js").read_text()
	res["the_tab_shows_it"] = "conn.connect_error ||" in source
	return _done("FAILED CONNECT PROOF", res)
