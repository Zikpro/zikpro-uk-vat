"""A2 proof: the FPH pre-submit gate verdict logic (valid / invalid / unavailable).

Unit-tests _fph_gate by stubbing the app-token fetch and HMRC validator response, and
confirms the shared filing step stops a live filing on 'invalid' and only warns on a sandbox one.

    bench --site erpnext.zikpro.local execute zikpro_uk_vat.smoke.verify_fph_gate.run
"""

import inspect

from zikpro_uk_vat import cockpit as ck


class _Resp:
	def __init__(self, status, payload):
		self.status_code = status
		self._p = payload

	def json(self):
		return self._p


def run():
	results = []

	def check(label, cond):
		results.append(bool(cond))
		print(f"[{'PASS' if cond else 'FAIL'}] {label}", flush=True)

	orig_token = ck._fph_app_token
	orig_get = ck.requests.get
	# neutralise the real FPH build so the header dict is deterministic
	orig_api = __import__("zikpro_uk_vat.api", fromlist=["get_fraud_prevention_headers"])
	orig_build = orig_api.get_fraud_prevention_headers
	orig_api.get_fraud_prevention_headers = lambda: {"Gov-Client-Connection-Method": "WEB_APP_VIA_SERVER"}
	try:
		# 1. no app token -> unavailable (fail-open)
		ck._fph_app_token = lambda sn: None
		v, _ = ck._fph_gate("x")
		check("no app token -> unavailable", v == "unavailable")

		ck._fph_app_token = lambda sn: "app-token"

		# 2. validator says VALID_HEADERS -> valid
		ck.requests.get = lambda *a, **k: _Resp(200, {"code": "VALID_HEADERS", "errors": []})
		v, _ = ck._fph_gate("x")
		check("VALID_HEADERS -> valid", v == "valid")

		# 3. validator reports errors -> invalid (BLOCK)
		ck.requests.get = lambda *a, **k: _Resp(200, {"code": "INVALID_HEADERS",
													  "errors": [{"code": "GOV_CLIENT_PUBLIC_IP_MISSING"}]})
		v, d = ck._fph_gate("x")
		check("errors -> invalid", v == "invalid")

		# 3b. the user is told which header, in HMRC's words, not shown the raw reply
		ck.requests.get = lambda *a, **k: _Resp(200, {"code": "INVALID_HEADERS", "errors": [
			{"code": "INVALID_HEADER", "message": "Value is not a public address", "headers": ["gov-client-public-ip"]}]})
		v, d = ck._fph_gate("x")
		check("names the header", v == "invalid" and d == "HMRC said: gov-client-public-ip: Value is not a public address")

		# 4. validator unreachable -> unavailable (fail-open)
		def _boom(*a, **k):
			raise ck.requests.RequestException("down")
		ck.requests.get = _boom
		v, _ = ck._fph_gate("x")
		check("validator unreachable -> unavailable", v == "unavailable")

		# 5. both filing routes post through _file_to_hmrc: a refused header check stops a live
		# filing before anything is sent, and lets a sandbox one through with the reason shown.
		posted = []
		saved = {n: getattr(ck, n) for n in
				 ("_filing_refusal", "_fph_gate", "_hmrc_production", "_hmrc_return_payload", "_sandbox_post")}

		def _post(settings_name, endpoint, json_data):
			posted.append(endpoint)
			resp = _Resp(201, {"formBundleNumber": "1"})
			resp.headers = {}
			return resp

		def _file(verdict, live):
			posted.clear()
			ck._fph_gate = lambda sn: (verdict, "stub reason")
			ck._hmrc_production = lambda sn=None: live
			return ck._file_to_hmrc({"settings": "x", "vrn": "567643603"}, "18A1", {})

		ck._filing_refusal = lambda c: None
		ck._hmrc_return_payload = lambda *a: {}
		ck._sandbox_post = _post
		try:
			out = _file("invalid", live=True)
			check("refused headers stop a live filing", out.get("fph_blocked") and not out.get("ok") and not posted)
			out = _file("invalid", live=False)
			check("refused headers only warn in the sandbox",
				  out.get("ok") and len(posted) == 1 and "stub reason" in out["header_warning"])
			out = _file("valid", live=False)
			check("good headers carry no warning", out.get("ok") and not out["header_warning"])
			out = _file("valid", live=True)
			check("good headers let a live filing through", out.get("ok") and not out["header_warning"])
		finally:
			for name, fn in saved.items():
				setattr(ck, name, fn)

		# 6. and the warning reaches the person filing, whichever button they used
		for route in (ck.submit_return, ck._file_approved):  # approving: test_companies files one and reads it
			check(f"{route.__name__} passes the warning on", 'res.get("header_warning")' in inspect.getsource(route))
	finally:
		ck._fph_app_token = orig_token
		ck.requests.get = orig_get
		orig_api.get_fraud_prevention_headers = orig_build

	passed = sum(1 for r in results if r)
	print(f"FPH GATE {passed}/{len(results)}", flush=True)
	return {"passed": passed, "total": len(results)}
