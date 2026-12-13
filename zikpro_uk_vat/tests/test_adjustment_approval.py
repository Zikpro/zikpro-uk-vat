"""A Preparer enters VAT adjustments; only an Approver or System Manager puts them into the figures.

A return is recalculated when it is filed, so an adjustment a Preparer could post alone, after
sending the return for approval, would be filed without the Approver having agreed to it.
"""

import frappe

from zikpro_uk_vat import cockpit, vat_adjustment_schedule
from zikpro_uk_vat.tests.test_live_filing_gates import _user

TAG = "ADJAPPROVAL"
PREP, APPR, SYSM = "adj_prep@example.com", "adj_appr@example.com", "adj_sysm@example.com"
PERIOD = ("2016-04-01", "2016-06-30")
DAY = "2016-05-15"
ADJ, SCHED = cockpit.VAT_ADJUSTMENT, cockpit.VAT_ADJUSTMENT_SCHEDULE


def _as(user, fn, *args):
	"""The result, or 'refused' when permissions stop it."""
	frappe.set_user(user)
	try:
		return fn(*args)
	except frappe.PermissionError:
		return "refused"
	finally:
		frappe.set_user("Administrator")


def _box4():
	return float(cockpit.get_return_figures(*PERIOD)["boxes"]["box4"])


def _clean():
	frappe.set_user("Administrator")
	for dt in (SCHED, ADJ):
		for name in frappe.get_all(dt, filters={"reason": TAG}, pluck="name"):
			doc = frappe.get_doc(dt, name)
			if doc.docstatus == 1:
				doc.cancel()
			frappe.delete_doc(dt, name, force=True, ignore_permissions=True)
	frappe.db.commit()


def prove_adjustment_approval():
	res = {}
	_clean()
	_user(PREP, [cockpit.PREPARER_ROLE])
	_user(APPR, [cockpit.APPROVER_ROLE])
	_user(SYSM, ["System Manager"])

	def enter(user, amount=40):
		return _as(user, cockpit.create_adjustment, DAY, "Other", "Box 4", amount, TAG)

	def state(dt, name):
		return frappe.db.get_value(dt, name, "docstatus")

	try:
		start = _box4()
		held = enter(PREP)
		res["preparers_entry_is_saved_not_posted"] = held["awaiting_approval"] and state(ADJ, held["name"]) == 0
		res["and_says_so"] = "Approver must confirm" in held["message"]
		res["figures_do_not_move"] = _box4() == start

		fig = _as(PREP, cockpit.get_return_figures, *PERIOD)
		res["waiting_entry_is_listed_with_the_figures"] = [a["name"] for a in fig["adjustments_waiting"]] == [held["name"]]
		res["and_warned_about"] = any("waiting for approval in this period: 1. They are NOT" in w for w in fig["warnings"])
		res["preparer_is_not_offered_confirm"] = fig["can_post_adjustments"] is False
		res["approver_is_offered_confirm"] = _as(APPR, cockpit.get_return_figures, *PERIOD)["can_post_adjustments"] is True

		res["preparer_cannot_confirm"] = _as(PREP, cockpit.confirm_adjustment, held["name"]) == "refused"
		res["still_not_posted"] = state(ADJ, held["name"]) == 0
		res["approver_confirms"] = _as(APPR, cockpit.confirm_adjustment, held["name"])["ok"]
		res["now_it_counts"] = state(ADJ, held["name"]) == 1 and _box4() == start + 40
		res["confirming_twice_changes_nothing"] = (
			_as(APPR, cockpit.confirm_adjustment, held["name"])["ok"] is False and _box4() == start + 40)
		res["no_warning_once_nothing_waits"] = not any(
			"waiting for approval" in w for w in cockpit.get_return_figures(*PERIOD)["warnings"])

		res["preparer_cannot_take_a_confirmed_one_out"] = (
			_as(PREP, cockpit.cancel_adjustment, held["name"]) == "refused" and _box4() == start + 40)
		res["approver_can"] = (
			_as(APPR, cockpit.cancel_adjustment, held["name"])["ok"] and state(ADJ, held["name"]) == 2 and _box4() == start)

		mistake = enter(PREP)["name"]
		res["preparer_removes_own_mistake"] = (
			_as(PREP, cockpit.cancel_adjustment, mistake)["ok"] and not frappe.db.exists(ADJ, mistake))
		res["approver_cannot_enter_one"] = enter(APPR) == "refused"
		alone = enter(SYSM)
		res["one_person_business_posts_directly"] = (
			alone["awaiting_approval"] is False and state(ADJ, alone["name"]) == 1 and _box4() == start + 40)

		# A schedule posts adjustments by itself later, so it waits in the same way.
		sched = _as(PREP, cockpit.create_schedule, cockpit.CAPITAL_GOODS_SCHEME, DAY, "Box 4", 70, TAG)["name"]
		listed = {r.name: r.docstatus for r in _as(PREP, cockpit.list_schedules)["rows"]}
		res["waiting_schedule_is_listed"] = listed.get(sched) == 0
		vat_adjustment_schedule.generate_due_adjustments(as_of=DAY)
		res["waiting_schedule_generates_nothing"] = _box4() == start + 40
		res["preparer_cannot_confirm_a_schedule"] = _as(PREP, cockpit.confirm_schedule, sched) == "refused"
		res["approver_confirms_a_schedule"] = _as(APPR, cockpit.confirm_schedule, sched)["ok"]
		vat_adjustment_schedule.generate_due_adjustments(as_of=DAY)
		res["confirmed_schedule_generates"] = _box4() == start + 110
		res["approver_cancels_schedule_and_its_adjustment"] = (
			_as(APPR, cockpit.cancel_schedule, sched)["ok"] and _box4() == start + 40)
	finally:
		_clean()
	print(f"ADJUSTMENT APPROVAL {sum(map(bool, res.values()))}/{len(res)}: {[k for k, v in res.items() if not v]}", flush=True)
	return res
