"""HMRC OAuth redirect landing (sandbox Connect flow).

Registered redirect URI is http://localhost:8002/oauth-callback, so this www page
handles the round-trip without needing a new URI registered. It exchanges the code
for tokens (via cockpit.complete_oauth) and bounces back to the cockpit. The frozen
production api.py callback is left untouched.
"""

from urllib.parse import quote

import frappe

from zikpro_uk_vat import cockpit

no_cache = 1


def _back(status, settings=None):
	location = f"/app/vat-cockpit?connect={status}"
	if settings:  # open the page on the company that was just connected
		company = frappe.db.get_value("VAT Settings", settings, "company")
		location += f"&company={quote(company)}"
	frappe.local.flags.redirect_location = location
	raise frappe.Redirect


def get_context(context):
	# HMRC returns ?error=access_denied when the user declines authorisation.
	if frappe.form_dict.get("error"):
		_back("denied")

	# Direct mode returns ?code&state; broker mode returns ?broker_code&nonce.
	started_for = cockpit.oauth_state_settings(frappe.form_dict.get("nonce") or frappe.form_dict.get("state"))
	settings, err = cockpit.complete_oauth(
		frappe.form_dict.get("code"), frappe.form_dict.get("state"),
		broker_code=frappe.form_dict.get("broker_code"), nonce=frappe.form_dict.get("nonce"))
	if err:  # the Connect tab shows this reason; "please try again" cannot help with a wrong VAT number
		frappe.cache().set_value(cockpit.connect_error_key(started_for), err, expires_in_sec=600)
	else:
		frappe.cache().delete_value(cockpit.connect_error_key(started_for))
	_back("error" if err else "success", settings or started_for)
