# UK VAT for ERPNext (base app)

Prepares UK VAT returns from ERPNext and files them with HMRC under Making Tax Digital. This
repository is **public**: no customer names, open faults, credentials or internal notes in it.

- `main` files live, `develop` uses HMRC's sandbox. They differ only in the environment constants and the
  version. Carry a change across by cherry-pick; never merge one branch into the other.
- `zikpro_uk_vat/api.py` builds the fraud-prevention headers HMRC checked. Do not change it without the
  owner's explicit agreement.
- Figures are always recalculated on the server. A return is prepared by one person and filed by another;
  only a System Manager may file alone.
- Run the proofs on a site with the test fixtures, on Frappe v15 and v16:
  `bench --site <site> execute zikpro_uk_vat.tests.ci_bootstrap.ensure_fixtures` once, then
  `bench --site <site> execute zikpro_uk_vat.tests.run_proofs.run`.
- After changing `public/js`, run `bench build --app zikpro_uk_vat` and commit the new file in `public/dist`.
- Say "HMRC recognised" only, never "approved" or "accredited".
