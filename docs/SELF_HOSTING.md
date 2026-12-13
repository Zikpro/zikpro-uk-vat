# Running UK VAT on your own server

For administrators who run their own Frappe and ERPNext. On Frappe Cloud none of this is needed.

**Sandbox testing works on any site, including a local one.** The points below matter for live
filing. A live filing also needs a production token from ZikPro: ask at info@zikpro.com before you
plan around it.

## What you need
- Frappe and ERPNext, version 15 or 16, with the scheduler running.
- A public web address with HTTPS (not `localhost`, a `.local` name or an internal address).
- A Government Gateway login enrolled for Making Tax Digital for VAT, for each VAT registration.

## Install
```
bench get-app --branch main https://github.com/Zikpro/zikpro-uk-vat
bench --site your.site install-app zikpro_uk_vat
bench --site your.site set-config host_name https://your.site
```
`host_name` must be the address your users type. HMRC sign-in returns to it, and our broker
recognises your site by it: if it changes, you have to connect again.

To update: `bench update`, or `git pull` in the app followed by `bench --site your.site migrate`
and `bench build --app zikpro_uk_vat`.

## Let the server reach
| Address | For |
|---|---|
| `api.service.hmrc.gov.uk` | HMRC, live |
| `test-api.service.hmrc.gov.uk` | HMRC, sandbox and the header check before each filing |
| `auth.ziktax.com` | ZikPro's broker, live |
| `oauth.ziktax.com` | ZikPro's broker, sandbox |
| `api.ipify.org`, `checkip.amazonaws.com`, `icanhazip.com`, `ident.me` | finding the server's own public IP address, which HMRC asks for (the first one that answers is used) |

## Pass on each user's real IP address
HMRC requires the public IP address of the person filing. The app reads it from `X-Forwarded-For`.

- **Only Bench's own Nginx in front:** nothing to do. Bench sets the header.
- **Another proxy in front of it** (Cloudflare, a load balancer, a reverse proxy): Bench's Nginx
  replaces the header with that proxy's address, so HMRC would be told the wrong one. Set up Nginx's
  `real_ip` module (`set_real_ip_from`, `real_ip_header`) for your proxy's addresses.
- **Users on the same network as the server, or on a VPN:** they must reach the site by its public
  address. A private address such as `192.168.x.x` cannot be sent to HMRC.

## Turn on two-factor login
HMRC is told when the person filing last confirmed a code, so a live filing is refused without it.

1. In System Settings, turn on Two Factor Authentication.
2. On the Role, turn on Two Factor Authentication for the roles that file.
3. The user signs out, then in again with their password and code. Social login does not count.

Frappe never asks `Administrator` for a code, so file as a named user.

## Check it before you rely on it
1. Open **UK VAT**, then **Connect**, and press **Get sandbox access**.
2. Enter the test VAT number it shows on the Company, then connect with the test login it gives you.
3. Open **Settings** and press **Check fraud-prevention headers**. It asks HMRC to check the details your server sends.
   Fix anything listed as an error: a live filing is stopped while there is one.
4. Prepare and file a return in the sandbox. Nothing reaches your real HMRC account.

## Backups
HMRC access is stored encrypted, using the `encryption_key` in the site's `site_config.json`. If you
restore the database without that key, connect to HMRC again.

## What this does not cover
- VAT groups: the app files one return for each company and does not combine them.
- If ZikPro's broker cannot be reached, HMRC access runs out within four hours and filing stops
  until it is back. Your records stay in your own database.
