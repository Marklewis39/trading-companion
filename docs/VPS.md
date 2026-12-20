# Running on a server (VPS)

The core can run day and night on a small Windows server next to MetaTrader 5, without the desktop window. You look at
it from your own PC through an encrypted SSH tunnel.

## Set-up
1. On the server, install MetaTrader 5, log in to your account and tick **Save password**.
2. Install Trading Companion on the server, open it once and finish the setup (choose MetaTrader 5). Close it again:
   only one core can run on the same data.
3. Run `scripts\vps-autostart.ps1`. It adds a scheduled task that starts `app-core.exe --headless` when you sign in and
   starts it again if it stops. `-Remove` undoes it.
4. The core starts when the Windows user signs in, so a rebooted server has to sign in by itself. Microsoft's
   [Autologon](https://learn.microsoft.com/sysinternals/downloads/autologon) does this and keeps the password encrypted.
   Anyone who gets into that server account is then signed in too: give the server a strong password, keep remote
   desktop closed to the internet where you can, and use the account for nothing else.

Why not a Windows service? Services run in a separate, invisible session and cannot reach the MetaTrader 5 window.

## Looking at it from your PC
The core listens on the server's own address `127.0.0.1` only. **Never open port 8765 in a firewall.** Use SSH (Windows
Server has an OpenSSH server as an optional feature) or a WireGuard connection with SSH inside it:

```powershell
ssh -L 8765:127.0.0.1:8765 USER@SERVER
```

While that window is open, go to `http://localhost:8765/#token=TOKEN`, or
`http://localhost:8765/?view=dashboard#token=TOKEN` for the full dashboard. `TOKEN` is the text in
`%USERPROFILE%\.trading-companion\headless.token` on the server. Treat it like a password: it can change settings and
trade. To lock out everyone who has it, delete the file and restart the core.

Use the same port number on both sides; other addresses are refused.

## If MetaTrader 5 stops
The core checks the connection every 10 seconds. When it is gone, the core sends no orders, starts MetaTrader 5 again and
reconnects, trying at most a minute apart. Stop-losses sit at the broker and keep working meanwhile. If a different
account is logged in afterwards, the core stays disconnected until you log in to the original one or restart the core.

## Emergency stop without the window
Put an empty file in `%USERPROFILE%\.trading-companion` on the server. The core looks at it all the time, whether or not
anybody is connected.

| File | What happens |
|------|--------------|
| `STOP` | No new trades. Open trades keep their stops and targets. |
| `STOP_ALL` | No new trades, and every trade the app opened is closed at the market price within about 5 seconds. Trades you opened yourself stay open. |

```powershell
New-Item "$env:USERPROFILE\.trading-companion\STOP_ALL"
```

Delete the file to allow trades again. The name has no ending such as `.txt`.

## Commands
| Command | What it does |
|---------|--------------|
| `app-core --headless` | Run as a server on port 8765 (`--port` for another) |
| `app-core --selftest` | Check the whole pipeline on a made-up market; exit code 1 if something fails |
| `app-core --backup` | Save the journal, practice account and settings to `backups\` (never keys or passwords) |
| `app-core --restore FILE` | Check a backup and put it back at the next start |

Logs: `logs\core.log` in the data folder. Crash reports: `crashes\`; they are never sent anywhere.

## Not available yet
A Linux/Docker image for crypto only: the launcher can use MetaTrader 5 or practice prices, not a crypto exchange.
