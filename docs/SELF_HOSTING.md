# Running UK VAT on your own server

For administrators who run their own Frappe and ERPNext. On Frappe Cloud none of this is needed.

**You can file live from your own server.** Live filing needs a production token from ZikPro and has a
monthly charge for each company: ask at info@zikpro.com before you plan around it. Sandbox testing is
free and works on any site, including a local one. The points below matter for live filing.

## What you need
- Frappe and ERPNext, version 15 or 16, with the scheduler running.
- A public web address with HTTPS (not `localhost`, a `.local` name or an internal address), which
  users reach directly or through your own proxy.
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

## Proxies and network: what HMRC must be told
The law requires every filing to describe the user's connection to your server: their public IP
address and port, your server's public address, and each hop between them. On your own server, your
proxy decides whether those are right.

**The user's IP address.** The app takes it from `X-Forwarded-For`.
- Only Bench's own Nginx in front: nothing to do.
- Another proxy of yours in front of it (Nginx, HAProxy, Traefik, a load balancer): Bench's Nginx
  replaces the header with that proxy's address, so every user looks like the proxy. Set up Nginx's
  `real_ip` module (`set_real_ip_from`, `real_ip_header`) for your proxy's address, and only for that
  one, or anyone could send a false address.

**The user's port.** HMRC asks for the port the user's device connected from, never 80 or 443. Bench's
Nginx does not pass it on. In the outermost proxy, the one users connect to, add this next to the
other `proxy_set_header` lines, and again after `bench setup nginx`, which rewrites the file:
```
proxy_set_header X-Client-Port $remote_port;
```

**Your server's public address.** The app asks a public service which address your server goes out
from, and reports that as the address users connect to. The two must be the same. They may differ if
you have several internet lines, a separate outgoing gateway or a VPN.

**Cloudflare, or any other CDN, web firewall or DDoS service.** Users then connect to that service's
address, and HMRC wants that address and the extra hop reported. The app does not do this yet. For
live filing, let users reach your server directly (in Cloudflare, "DNS only").

**Users on the same network as the server, or on a VPN to it.** There is no public address to report,
so a live filing is stopped. File from outside that network, or host the server elsewhere.

**HTTPS ending at your proxy.** It must pass on the original host name, and `host_name` must be the
public `https://` address, or HMRC sign-in cannot return to your site.

**Check the values, not only the result.** HMRC's header check finds missing or badly formed details. It
cannot know that an address belongs to your proxy and not your user. Sign in from outside your
network, open your own User record and compare **Last IP** with what a "what is my IP" page shows you.

## Turn on two-factor login
HMRC is told when the person filing last confirmed a code, so a live filing is refused without it.

1. In System Settings, turn on Two Factor Authentication.
2. On the Role, turn on Two Factor Authentication for the roles that file.
3. The user signs out, then in again with their password and code. Social login does not count.

The app does not file live as `Administrator`, because a shared account does not show who filed. Use a named user.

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
