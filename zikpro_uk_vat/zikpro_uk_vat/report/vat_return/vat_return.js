frappe.query_reports["VAT Return"] = {
	filters: [
		{
			// A list, not a link: the VAT roles may not open the Company record itself.
			fieldname: "company",
			label: __("Company"),
			fieldtype: "Select",
			options: [],
			on_change: (report) => report.set_filter_value("vat_return", ""),
		},
		{
			// The return carries its own company and dates, so it is all the report needs.
			fieldname: "vat_return",
			label: __("VAT Return"),
			fieldtype: "Link",
			options: "UK MTD VAT Return",
			reqd: 1,
			get_query: () => {
				const company = frappe.query_report.get_filter_value("company");
				return company ? { filters: { company } } : {};
			},
		},
	],
	async onload(report) {
		const { companies, current } = await frappe.xcall("zikpro_uk_vat.cockpit.get_companies");
		const chosen = report.get_filter_value("vat_return");
		const of_return = chosen && (await frappe.db.get_value("UK MTD VAT Return", chosen, "company")).message;
		const filter = report.get_filter("company");
		filter.df.options = companies.map((c) => c.name);
		filter.refresh();
		filter.set_input((of_return && of_return.company) || current);
	},
};
