# Phone access: Tailscale only, HTTPS, and a custom domain

CVA can serve a small chat page to your phone's browser. The open chat streams to it as it happens; you
type, or record a voice message (the Mac transcribes it), answer Claude's questions, stop a reply and switch
chats. Spoken replies come to the phone as short audio clips (the speaker button turns that off: then they play
on the Mac). Settings, agents and the rest stay on the Mac. The page reconnects by itself after a drop and fills
in what it missed; the dot at the top shows Connected / Reconnecting / Offline.

Every request needs the secret token in the link, even on the Mac itself. Anyone who has the link can chat with
Claude on your Mac, so keep it private.

If the Mac runs two Tailscale clients at once (the Tailscale app and Homebrew's `tailscaled`), only one of their
addresses can answer the phone. CVA uses the right one and Settings shows a warning; quit the other one
(`sudo brew services stop tailscale`).

Settings > Permissions & Security:

| Setting | What it does |
|---|---|
| **Phone access** | Turns the phone server on (port 8765). |
| **Who can connect** | **Tailscale only** (default): listens on `127.0.0.1` and on your Mac's Tailscale address (`100.x.y.z`), so only your own devices on your tailnet can reach it. **This Mac**: `127.0.0.1` only; use it with the secure address below, which proxies to it. **LAN**: every interface (`0.0.0.0`), so any device on your Wi-Fi can reach it (the token is still required). LAN asks you to confirm first and shows a warning while it's on. |
| **Secure address (HTTPS)** | Runs `tailscale serve --bg 8765` on your click and shows the `https://<your-mac>.<tailnet>.ts.net` address. Phone browsers only allow the microphone on HTTPS, so use this address for voice. |
| **Phone link / Pairing QR…** | The links (with the token) and a QR code of the best one (HTTPS, else Tailscale, else LAN) to scan once with the phone's camera. |

## Setting up Tailscale (once)

1. Install Tailscale on the Mac (tailscale.com or the App Store) and on your phone, and sign in to the same
   account on both.
2. In CVA, turn on **Phone access** and leave **Who can connect** on **Tailscale only**.
3. Press **Set up secure address (Tailscale)**. The first time, Tailscale may say that Serve/HTTPS isn't enabled
   for your tailnet. CVA then shows a link to the Tailscale admin page: enable it there and press the button again.
4. Press **Pairing QR…** and scan it with the phone's camera. Add the page to your home screen if you like (it
   works as an app). Allow the microphone when the phone asks.

CVA never runs `tailscale serve` by itself. To turn the HTTPS address off again, run
`tailscale serve --https=443 off` in Terminal (or `tailscale serve reset`).

If you used **Allow LAN / Tailscale** before version 1.3, CVA switches you to **Tailscale only** once, because the
old switch opened the server to your whole Wi-Fi. Pick **LAN** again if you really want that.

## Advanced (later): your own domain

Not built into CVA. If you'd rather use an address like `https://cva.example.com` than the `ts.net` one, this
is the usual setup. It stays private, because the name points at a Tailscale address that only your tailnet can reach:

1. **DNS:** create an `A` record such as `cva.example.com` pointing at the Mac's Tailscale IP (`100.x.y.z`;
   `tailscale ip -4` shows it). Only devices on your tailnet can reach that address.
2. **Certificate:** the domain can't be checked over HTTP from the internet, so use a Let's Encrypt **DNS-01**
   challenge (your DNS provider's API token proves you own the domain).
3. **Reverse proxy:** run [Caddy](https://caddyserver.com) on the Mac with the DNS plugin for your provider. It gets
   and renews the certificate with DNS-01, and proxies to CVA:

   ```
   cva.example.com {
       bind 100.x.y.z
       tls {
           dns cloudflare {env.CLOUDFLARE_API_TOKEN}
       }
       reverse_proxy 127.0.0.1:8765
   }
   ```

4. In CVA, set **Who can connect** to **This Mac**, so only the proxy reaches the server, and open
   `https://cva.example.com/?token=…` on the phone (the token is in Settings > Phone link).
