# ED Slipstream

*Less drag, more flying.* (Formerly ED Logbook.)

> **Upgrading from ED Logbook:** the plugin folder is now `ED_Slipstream`. Delete the old `ED_Logbook` folder from EDMC's plugins folder before adding the new one (both would try to use port 8899). Your data folder is moved over automatically on first start, so nothing is lost.

An add-on for [EDMarketConnector](https://github.com/EDCD/EDMarketConnector) (EDMC) that adds a companion dashboard for Elite Dangerous, opened in your web browser, on Windows and Linux. It is an EDMC plugin only: EDMC does the talking to Inara, EDSM, EDDN and Frontier, and ED Slipstream builds on what it provides.

It reads your game journals **once**, stores what they mean in a small database, and from then on
only reads what's new. That means it starts in about a second, even after years of play, and closes instantly.

**Version 1.0 includes:**

| Tab | What you get |
|---|---|
| Overview | Balance, ship and location, live status, **hourly income**, **cargo**, **landing pad diagram**, massacre summary, **the latest journal log lines** |
| Combat | Everything combat: a running **net-profit chart** (bounties, bonds and combat missions less ammo, repairs and rebuys), kills (bounty vs combat-zone bond), cost per kill, unredeemed vouchers, targets / factions / systems, recent kills, a combat-only transaction ledger, and your massacre stacks (kills to go, which giver is holding you up, calibration) |
| Missions | All active missions with destination, reward and time left |
| Ships | Your whole fleet with where each ship is parked, plus full loadouts and one-click **Open in Coriolis / EDSY** |
| Trade | **Solo trade routes**: the best buy-here, sell-there runs near you for your ship's hold and jump range, each with the best thing to bring back. Pick a ship (the biggest hauler is the default) and the hold, jump range and landing pad are taken from it: a Large-pad ship is limited to stations known to have Large pads, a Medium one can use everything. Routes are shown as FROM / TO cards with the return trade underneath. Prices come from EDDN (receive-only), so it fills up as other commanders visit markets |
| Carrier | Your **fleet carrier**: balance, tritium, space, crew, open trade orders; its own **ledger and zoomable balance graph**; and a **trade calculator** for carrier-commission hauling |
| Ledger | Zoomable credits-over-time chart with money in/out bars and markers for ship purchases and rebuys. The breakdowns and transaction list below follow whatever range you're looking at. **Live:** new transactions appear and flash as they happen |
| Log | A **live journal log**: every event as the game writes it, newest first, with filters you can save as your default |

All commanders on this PC are tracked separately. Pick one from the **CMDR** menu at top right.
"Auto" follows whoever is playing.

---

## Install

ED Slipstream is an add-on for [EDMarketConnector](https://github.com/EDCD/EDMarketConnector) (EDMC). EDMC already handles
everything that talks to the outside world (**Inara, EDSM, EDDN and signing in to Frontier**), so ED Slipstream has no accounts, keys or uploads of its own.

1. Install EDMC (<https://github.com/EDCD/EDMarketConnector/wiki>) and set up Inara/EDSM/Frontier there as you normally would.
2. In EDMC open **File > Settings > Plugins > Open** (the plugins folder). Copy the whole **`ED_Slipstream`** folder from the zip into it
   (so `plugins/ED_Slipstream/load.py` exists). Restart EDMC.
3. A line **"ED Slipstream: http://127.0.0.1:8899/"** appears in EDMC's window. Click it to open the dashboard.
   ED Slipstream starts and stops with EDMC and keeps its own settings and database in your user data folder (see below).
4. **Fleet carrier upkeep:** if you own a carrier and EDMC is signed in to Frontier, EDMC hands ED Slipstream Frontier's carrier readings
   (about every 15 minutes) and the Carrier tab shows exact balance, upkeep and service costs.
5. **Overlay:** Settings > Overlay > *Over the game* draws inside EDMC's own window loop, so it needs the same Python **tkinter** EDMC already uses.

Notes: ED Slipstream reads the journals itself (the folder EDMC is using). If the web port 8899 is taken, change `"port"` in `config.json`.
Remove the plugin by deleting its folder. **Not yet tested inside a real EDMC**: the plugin glue is tested against a stand-in, so please report problems from EDMC's log (File > Settings > Plugins shows the log folder; lines mention `ED_Slipstream`).

### Settings and data
Settings are saved in `%LOCALAPPDATA%\EDSlipstream` (Windows) or `~/.local/share/edslipstream` (Linux), together with the database `logbook.sqlite`. Deleting that folder resets everything. If the web port 8899 is taken, change `"port"` in `config.json`. After an update that changes how things are read, the database rebuilds itself from your journals the first time (about 10 seconds for 250 MB of journals).

---

## Being kind to EDDN

ED Slipstream never asks EDDN for anything. It holds **one** listening connection and keeps what it hears in its own database; the Trade tab and the carrier calculator only read that copy, so refreshing, changing filters or opening tabs costs EDDN nothing. If the connection drops it reconnects with growing pauses (5 seconds up to 15 minutes). Once you pick a start system in the colonisation planner it also keeps scans and signal reports for systems within 40 ly of it, and nothing else from those messages. Station types (needed for the landing-pad filter) come from the same stream and from your own dockings.

---

## Settings

Open the **Settings** tab (right end of the tab bar). **General** has "Quit ED Slipstream when I close the browser" (only used when running outside EDMC for development; in EDMC it follows EDMC).
**Overlay** is below.

## The game's live files (0.8)

Besides the journal, the game keeps a few small files up to date. ED Slipstream reads them while you play and never stores them:
`Status.json` (live balance, fuel, pips, destination, state flags), `Cargo.json`, `NavRoute.json`, `Market.json`, plus new in 0.8:
`ModulesInfo.json` (power draw per module, shown on the Ships tab for the ship you are flying), `Shipyard.json` (ships for sale, shown on the Carrier tab when you last opened your own carrier's shipyard) and `ShipLocker.json` (on-foot supplies, shown on the Overview).

## Overlay

Settings > Overlay draws your **landing pad diagram** (after docking is granted; same picture as the Overview tab, without the number and station name since the game shows those; *Mirror* flips it if your green lights are on the left; outposts and settlements get a plain "Pad N" line instead), the **bounty on a ship you just scanned**, the **reward when you collect it** and your **bounty total this session**.
Show it *in this page* (a floating panel you can drag), *over the game*, or both.

* **Over the game** is a separate small see-through, always-on-top window. It only reads ED Slipstream's own data and never touches the game, its memory or its files (the same approach as other overlays that run beside the game). Needs Python's **tkinter**, which EDMC already uses for its own window.
* It shows over Elite in **borderless or windowed** mode. Exclusive fullscreen can't be drawn over by any overlay. On Wayland the desktop decides whether a window may stay on top of a game; if it hides, use borderless or an X11 session.
* **Follows the game window:** on Linux (X11) and Windows the overlay finds Elite's window (titled "Elite - Dangerous (CLIENT)") and positions itself from that window's top-left corner, so it lands on the right monitor. The terminal prints where it found the window and the window's state. *Always show something* keeps a line up even when there is nothing to report, for setup. On Linux, *Window type* offers *Notification*, which sits above other always-on-top windows (try it on KDE if the game covers the overlay).
* **Placing it:** Settings > Overlay > *Move the over-the-game overlay*, drag it, press *Done moving*. Outside of moving, clicks go straight through to the game (Windows and X11). *Show a sample* keeps a sample on screen until you press *Hide the sample*, so you can switch to the game and check it. The terminal narrates everything the overlay does (`overlay: ...` for ED Slipstream, `overlay window: ...` for the window itself: screen size, display type, when it is shown or hidden, and any error). If the window won't start, the reason is also shown in Settings.
* With "over the game" on, ED Slipstream keeps running when you close the browser, so the overlay stays up.

## Log filtering and the pending-income estimate (1.2)

* **Log tab:** click a row to open it, and buttons appear beside it: **Hide <event>** (or **Unhide**, for rows your filters hide), and **Only <event>**, which temporarily lists just that event type (a chip at the top shows it; press ✕ to go back). **Show hidden** lists the hidden events too, dimmed, so you can unhide them. Hiding or unhiding changes your filters; *Save as default* in Filters keeps them. *Only* and *Show hidden* are never saved.
* **Combat tab (1.17):** the Massacres tab is now **Combat**. Combat-zone bond kills are recorded alongside bounties, massacre/assassination/destroy missions count as "Combat missions" in the ledger, and the new chart and cards follow whatever time range you zoom to. Run `ED Slipstream` once after updating; the database rebuilds itself from your journals.
* **Trade ship data (1.17.1):** choosing a ship on the Trade tab fills in its cargo hold and its **laden jump range** (the journal's range is for an empty hold, so it is scaled for a full hold on a full tank; the empty figure is shown beside it). Type your own numbers to override either; pick another ship to go back to automatic.
* **Calmer Settings page (1.22.3):** the overlay settings show what you use most (where to show it, Arrange / Show examples, the bubbles and your groups) and fold the rest away: how it works, frame position, behaviour and window options, the journal replay, and notes. Nothing was removed.
* **Windows overlay placement (1.22.2):** the game window is now measured the way your own windows are (on a scaled screen Windows otherwise reports a different position, which could land the overlay on the wrong monitor, e.g. over your browser), the overlay is placed relative to the game's picture rather than its title bar, a minimised game is ignored, and the overlay is re-pinned above other windows with Windows' own "topmost, don't take focus" call. Nothing changes on Linux. **Elite must run in Borderless (or Windowed) mode:** Windows cannot draw a normal window over a game in exclusive Fullscreen, so there the overlay shows over the desktop and browser instead, which is what that looks like. The overlay reports whether it found the game ("game window found: ..." or "not found") in the EDMC log, or the terminal when run standalone; the Settings tab has a Re-detect button.
* **Fix (1.22.1):** one unreadable journal file can no longer stall the import of the others or leave the "Importing your journal history" banner up; the EDMC log now says how many journal files were read at start (look for "Reading N journal file(s)").
* **Massacre kill counting fixed (1.23.3):** the tracker remembered "one bounty counts as two kills" from an older stack and kept using it, so a new stack could read all done after about half the kills. Now every new stack starts at one kill per bounty, and the game's first "objective complete" settles it from the evidence (kills since the missions were accepted against the kills they needed; clean runs only, and never when you hand-calibrated). When the weight is corrected, all open missions are counted again from your bounties. Kills that leave no Bounty line (a fighter's or crew's) show up as the game reporting a mission done early; they are now counted for the other givers' missions too instead of leaving them behind. Checked against a real 20-mission, 115-kill stack.
* **Massacre overlay lists every faction (1.23.2):** a station can hold 7 factions and the stack list used to stop at 6 with "+1 more"; it now shows up to 10 before summarising.
* **Snappier pages (1.23.1):** switching the earnings-per-hour view (or tracking a trade) now refreshes every page straight away instead of waiting for the next journal event, the Overview fetches its log lines and money graph together, and the heavier answers (live status, money graph, ledger and combat charts, missions, ships) are kept for a few seconds on the PC and thrown away the moment a journal line or a setting changes. Nothing is sent anywhere; this is local to ED Slipstream.
* **Earnings per hour is a running average of recent play (1.23):** by default the figure averages every session of the last 7 days (a crash and quick restart is just one session), counting only time played: time the game was down and stretches of 20+ minutes with nothing in your journal (away from the keyboard) are left out. A drop-down on the Income card switches to **This session only**, with the other figure shown beside it; the overlay's earnings-per-hour follows the same choice. "Played" shows play time. It is an estimate from journal events, so a very quiet stretch (long mining with no refines, say) can read as away.
* **Trade and cargo overlay (1.21):** press **Track this trade** on a route in the Trade tab and the overlay can show it: where it is going and what, and when you are docked at either end, what to buy there (how many more tonnes, at what price) or sell (and about what it fetches), with a **progress bar** of how much is loaded against the planned tonnes. Three new widgets (add them as bubbles like the others, each *popup* or *always on*): **Trade** (a popup stays up the whole time you are docked at either end), **Cargo hold** (what is in the hold, with a fill bar) and **Cargo missions progress** (a bar per cargo mission, counted from the game's own hand-in tally for multi-trip hauling jobs, so a 1,200 t job with a 100 t hold still reads right; ordinary deliveries show what is in the hold). Cargo popups appear when the hold, a market or a mission changes. Reads only your journal; nothing is sent anywhere. Your missions are re-read from your journals once on first start.
* **Fix (1.20.3):** 1.20.2 merged every journal file into one endless session (each file starts with a Commander line seconds before LoadGame, which looked like a restart). Only a real gap under 30 minutes between the last in-game event and the next LoadGame joins sessions now, and your sessions are rebuilt from your journals on first start.
* **Sessions survive a crash (1.20.2):** if the game comes back within 30 minutes of its last journal event (a crash, or a quick restart), it is the same session: kills, earnings and pending vouchers carry on, and the time the game was down is left out of the hours so credits per hour does not sag while you relaunch. A longer break starts a new session as before. The database rebuilds itself from your journals on first start, so older crashes are merged too.
* **Mission overlay kills (1.20.1):** the *Mission progress* popup now says how many kills your open massacre missions need, as `62/90 kills · 28 to go` (the biggest giver per target faction, as in the Combat tab), or `28 kills to go across 2 targets` when you are stacking several.
* **Colonisation planner (1.20):** the Colonisation tab starts with *Where to build*. Give it a start system (blank means where you are) and a goal (best all-round start, mining, hauling and trade, wing-mining missions, bounty hunting, big population) and it ranks the uninhabited systems within 10 to 30 ly, each with a score, the reasons, how complete its data is, and a suggested first build. The rules (ground slots from size, atmosphere, terraforming, metal content and geology; what each activity wants) come from the player-made colonisation guide, so the scores are rules of thumb, not Frontier's numbers. Data comes from your own journals first (scans, FSS and surface signals, system population), then EDDN scans of systems near the start system (the existing listener keeps only those, nothing extra is requested), then, only if you tick the box, EDSM: at most 6 systems per search, one request at a time with a pause between, each answer kept for a week. It cannot tell you whether a system is already claimed, its orbital slots, or its factions' state: check those in the galaxy map or on Raven Colonial.
* **Colonisation tab (1.19):** always available, no extra plugin needed. Choose a system and it lists your construction sites there from the game's journal: percent complete, what is still needed (counting everyone's deliveries), trips for your hold, what you delivered. The figures update while you are at the site, which is when the game reports them. Optionally tick *Also look each site up on Raven Colonial*: when the tab opens it asks ravencolonial.com for the shared project at each site (one GET carrying only the system address and station ID, kept five minutes, refreshes held to one per half minute, nothing written there) and shows the project name, architect, a link to the build and its Discord, plus an "On Raven" column beside your own remaining figures. That column assumes Raven's `commodities` list is what is still needed, as the Raven Colonial EDMC plugin sends it. It is off by default.
* **Income:** bounties and combat bonds now count as income when you **hand them in**, not when you kill. Until then they are **pending**: the Income card shows what is waiting (vouchers, missions ready to hand in, and an estimate for unfinished massacre missions based on kills so far) and a "≈ per hour if you handed in everything now" figure beside the real per-hour. Missions count only when completed. If you die, the card notes what was still unclaimed ("what could have been"). Only missions accepted this session feed the per-hour estimate.
* **Overlay:** after a kill it shows the reward as pending, the pending total with the per-hour estimate, and (for a few seconds after a kill or a mission event) mission progress with its estimated value. Two new checkboxes in Settings > Overlay control these.
* **Massacre stacks on the overlay (1.3):** a "Massacre stacks" block lists each target faction (kills done / needed, kills to go, total reward, how many missions are ready) with every mission giver's share beneath it. Settings > Overlay chooses when it shows: *while docked at stations where I take these missions* (default: the stations where you accepted a massacre mission in the last 14 days, or where open ones are handed in), *whenever I am docked*, or *all the time* to follow progress as you kill. Givers are sorted by size. The biggest carries a "◀" (its number is the stack size, since one kill counts for every giver at once) and each smaller giver shows how far under it is ("-10" = ten more kills' worth of missions fit without an extra kill). Before you have any kills the lines show just the needed count; once the stack is under way they switch to done/needed. Aim to make the numbers equal.
* **Stack ratio (1.4):** each stack now shows a ratio = all mission kills ÷ kills you actually need (the biggest giver's total). 1.0 means missions from a single faction; higher means one pirate counts for more missions. Also shown: reward per needed kill, a Sum line, and per giver a Δmax (difference to the biggest stack; the biggest shows its lead over the runner-up, negative). On the overlay it is one extra line under the header; on the Massacre tab it is two extra stats, Δmax beside each giver and a Sum line.
* **Also look for (1.4.2):** the game's journal doesn't include the mission board itself, so ED Slipstream can't read what is on offer. Instead each stack gets an orange "Also look for:" line naming factions that gave you massacre missions against the same pirate faction in the last 30 days but have none open now. Missions between two warring factions (non-pirate targets) are ignored, so they never appear. Filter the board by the target faction in the stack header and pick from the factions named.
* **Stack stations by faction (1.4.5):** the "while docked at stations where I take these missions" setting now also shows the stacks at any station run by a faction that gave you pirate massacre missions in the last 30 days (or has some open), since the same faction offers the same board at its other stations. If the stacks don't appear where you expect, set Settings > Overlay > "Show the massacre stacks" to *whenever I am docked*. Your saved choice stays as it was when you update.
* **Live credits graph (1.5):** the Overview has a Credits graph of your balance over the last 1, 3, 6 or 24 hours (blue). A dashed orange line shows the balance plus what is pending: bounties and bonds not yet handed in and, at the right edge, missions ready or part-way done. When a voucher is handed in the blue line climbs up to where the dashed line already was, so the estimate is filled in by the real money.
* **Popups (1.6):**
  * **Scan:** the popup now names the pilot and their ship, then the bounty (`Jane Example · Anaconda` / `Bounty 120,000 cr · Pirates`).
  * **Scanned pilot killed:** if the Bounty event matches the ship you scanned (same ship type and faction, within 10 minutes), the popup reads `Killed Jane Example · Anaconda` / `Bounty 118,000 cr acquired · pending`. The money is still pending until you hand the voucher in. The journal never names the victim of a kill, so this match is by ship type: two pilots of the same ship in a row can be mixed up.
  * **Mission kill:** each kill of a massacre target shows which of your missions it counted for, e.g. `Ellis Union #2/3  9/15  6 to go`, or `✓ full` when that mission is complete and waiting for the game to mark it. `#2/3` means the second of that giver's three open missions (oldest first). This uses the "Mission progress" toggle.
  * **Earnings per hour:** *Earnings per hour on each popup* (on by default) adds `≈ 3.4M/hr` to the end of each popup. *Earnings per hour, always on* (off by default) keeps the separate estimate line up all the time.
* **Replay (1.6):** Settings > Overlay > *Replay a journal to test the popups* plays any of your recent journals through the overlay at 1x to 30x, optionally skipping the first minutes. It uses a scratch database in a temporary folder (seeded with your 20 earlier journals so open missions are known) and deletes it afterwards, so your real data is untouched and the game is never involved. Per-hour figures are scaled back to real time, so they are close to what you'd have seen, not exact.
* **Overlay layout (1.7):** the overlay is now one movable, resizable **frame** holding separate **widgets**: landing pad, scan, kill, mission kill, pending vouchers, earnings per hour, mission progress and massacre stacks. In Settings > Overlay press *Arrange the overlay*: every widget shows an **EXAMPLE** (built from your latest journal entries where there are any, made up where there aren't, and labelled either way). Drag a widget anywhere inside the frame, drag the frame's empty parts to move it, drag its corner to resize it, or type its position and size. Each widget has its own **size**, **see-through level** and **display mode**: *Always on*, *Popup* (appears when it happens, then fades) or, for earnings per hour, *Added to each popup*. A widget you haven't placed is stacked from the top of the frame, so a fresh install looks like before; *Stack widgets automatically* undoes your placements. Positions are stored as a share of the frame, so resizing the frame spreads the widgets with it. Settings from older versions are converted on first start.
* **1.7.1:** arranging is much lighter (examples are built once every few seconds, and the windows are only touched when something changed). Mirroring and turning the pad diagram, and the "widest a widget may get" slider, are gone: a widget wraps at the frame's width, so size the frame and the widget's size instead.
* **EDDN prices in the trade calculator (1.10):** ED Slipstream now listens (receive-only, nothing is sent) to EDDN, the relay EDMC and other tools publish market data to, and keeps the goods stations really have for sale or want (at least 200 t), for 72 hours; fleet carriers are left out. In the calculator, commodity 1's drop-down lists the best trades near you first (profit per tonne), and picking one fills in the cheapest station selling it and the dearest one buying it, with prices and the runners-up. Commodity 2 then lists the best things to bring back between those two stations. "Look near ... within N ly" narrows it (default: your current system, 150 ly). It only learns what is published while ED Slipstream runs, so it fills over the first hours; the status line says what it has heard. Turn it off with the *Listen to EDDN* box. Only about 40 commonly traded goods are listed and kept (`COMMON` in `edslipstream/commodities.py`). Python has no ZeroMQ built in, so the few bytes of the protocol needed are written out in `edslipstream/eddn.py` (no install needed).
* **Carrier space, route following and one Discord message (1.11):** the calculator now works out *cargo moved* itself: the carrier's 25,000 t, minus what services take (crew and packs, fixed), minus room for tritium (your tritium purchase order if bigger, otherwise a full 1,000 t tank is always left free). It uses Frontier's reading when EDMC has sent one, otherwise the journal's last carrier screen; untick the box to type your own figure. *Follow the carrier* moves the status message by itself: a jump booked to one of your two systems means "in transit" (with the departure time as arrival), arriving means unloading/pending, and a jump somewhere off your route is ignored. In the Discord block, paste a channel's **webhook URL** (Channel settings > Integrations > Webhooks) and ED Slipstream posts the status, both trades and the summary as ONE message and edits that same message whenever anything changes (or posts it again if you deleted it). The URL is a password for that channel: it is kept in ED Slipstream's config on this PC, shown hidden, and never logged. It only talks to Discord when you connect it. (1.13: the calculator page is simplified to: pick the commodity and the one to bring back, then a numbered *Set up the carrier* list (jump here, set these two orders here, jump there, set these two orders there), with the current step highlighted. At each station the carrier **sells** what just arrived and **buys** what loads; each order is ticked off (or shown with ≈ and its real price) when EDMC reads the carrier's market. The game does not always accept the exact price you want, so the carrier's real order prices from the last reading at each system are used for the profit figures and the Discord message. Everything else (commission, stations, prices, EDDN range, status, Discord) is under *Prices, stations and options* and *Discord*. Loaded stock now also counts goods bought through a purchase order. 1.12: *loaded and pending leaving* is detected from a Frontier reading taken in the carrier's current system: once the leg's commodity is in stock at 95% or more of the planned cargo, the status becomes Pending. 1.11.1: the copy-and-paste message boxes are gone; status and arrival are filled in automatically and only editable when *Follow the carrier* is off.)
* **Pending money fix (1.9.3):** vouchers you had not handed in were never written off when your ship died, so every old death left phantom pending money (the live money graph's dashed line showed billions too much). They are now lost at death, and any voucher still open after 14 days is left out of the estimate, with a note under the graph saying how much. The database is rebuilt once on update.
* **Bubbles and groups (1.9):** the overlay is drawn as ONE window the size of its frame (nothing is created, moved or raised per widget, which is what made arranging lag), and the examples shown while arranging are pulled from your journal once and then cycled. In Settings > Overlay the widgets are **bubbles** in a plain list. Drag a bubble into a **group** and it becomes a **line item** there, with its own display mode (always on, popup, or added to each popup); drag line items to reorder them, to another group, or back onto the bubble list to remove them. The same bubble can be in several groups with different settings. A group has the shown/hidden switch, size, see-through level and position, and its items appear together in that place; while arranging, the examples take turns, then show all together. There is always a *Default* group. A group less solid than the most solid one is drawn dimmer rather than truly see-through (one window has one see-through level). Settings from 1.7/1.8 are moved into groups on first start. Popup line items also have a **stays N seconds** setting (3 to 600; the usual is 45 for a scan, 20 for a kill, 25 for the rest).
* **Removed (1.7):** the EDMC Modern Overlay mode, and the Settings text about Inara/EDSM/EDDN/Frontier (EDMC does all of that; ED Slipstream still receives fleet carrier readings from it).
* **How accurate is the mission count?** The journal never says which mission a kill counted for, so the count is a model: each kill of the target faction advances the oldest unfinished mission of every giver. ED Slipstream snaps to the truth whenever the game marks a mission complete, learns whether a kill is worth 1 or 2, and you can type the real in-game progress into any mission on the Massacre tab. Kills by a wingmate don't appear in your journal, so they are missed.
* **Click-through fix (1.5):** on Linux the overlay now makes the window manager's frame click-through as well as the window itself, and re-applies it after the overlay resizes or is recreated. The EDMC log says `click-through applied to N window(s)`.
* **Layout:** the overlay grows downwards, not sideways. Long lines wrap at a width you choose (Settings > Overlay > *Widest it may get*), so it stays on one monitor.

## How the numbers work

**Hourly income** counts *value earned* during the current session, not cash received:
bounties and combat bonds count when you get the kill, trade counts profit (sale minus what you paid),
and selling mined goods counts the full sale. That way a 2-hour massacre run shows the rate you're
actually earning, before you cash in.

**Balance and ledger** follow real wallet movements. Each time you log in, the game reports your true balance.
If the tracked total differs (because of something ED Slipstream doesn't model yet), an "Unaccounted"
line makes up the gap, so the graph never drifts.

**Quitting:** close the browser tab (or window) and ED Slipstream shuts itself down about 10 seconds later. A page reload
doesn't count, and neither does a tab that's merely hidden. If a browser crashes or the PC sleeps, a tab that has been
silent for 2½ minutes is treated as closed. Phones or other PCs viewing the dashboard count as open tabs too.

**Fleet carrier ledger**: the journal reports your carrier's balance only when you open its screens
(CarrierStats / CarrierFinance) and on every bank transfer. Deposits and withdrawals are exact. Everything else that moved
the balance between two readings (freighter commission, upkeep, services) is one *inferred* line, "Income (inferred)" or
"Upkeep & costs (inferred)", so the graph is always true even though the split isn't knowable. If your journals were
collected from different times, the gaps between them show up as big inferred lines. Your journals list the same carrier
under three different CarrierIDs; ED Slipstream treats a shared callsign as one carrier.

**Trade calculator** (Carrier tab): a port of the "Fleet Carrier Money Making" spreadsheet, with the same formulas and the same
Discord message wording (checked against the sheet's own numbers). For each of two commodities, carrier cut = (station sell price
- station buy price) x commission; the carrier sells to freighters at buy price + cut. Station and system are entered station
first, as in the sheet's data (its column headings are the other way round). Prices can be typed, or filled from the last time you
opened that station's commodity market in game (read from `Market.json`; open the market at both stations first). The arrival time
is entered in your browser's own time zone and becomes the Discord timestamp, so it doesn't need the sheet's fixed 6-hour offset.
What you enter is saved.

**Massacre tracking**: the game doesn't record which mission a kill counted toward. ED Slipstream uses the
stacking rule players rely on: each pirate kill from the target faction advances the oldest unfinished
mission from *each* mission-giving faction. Extra kills spill into that giver's next mission.
- In your 2025 journals one bounty was worth **two** mission kills (a 15-kill mission finished after 8
  bounties; 126 kills of need after 64 bounties), while 2019 shows one. ED Slipstream learns this from the first
  "objective complete" in a stack and rescales the open missions, so it needs no setting.
- When the game marks a mission complete (`MissionRedirected`), the count snaps to the truth.
  The Massacres tab shows how often the estimate was exactly right.
- If the count drifts, type the in-game value into the mission's box and press Enter. These calibrations
  are stored separately and survive rebuilds.
- Massacre missions that don't target pirates can't be tracked through bounties. They're flagged and
  kept out of the count so they can't take kills from the others.
- Because the full history is in the database, closing and reopening ED Slipstream mid-stack loses nothing.

**Ledger chart**: your balance is shown hour by hour from your first logged transaction to now.
- Drag the blue window in the **timeline strip** under the chart to move through time. Drag its edges to zoom. Click anywhere on the strip to jump there.
- Use the **height strip** to the right of the chart the same way to zoom in on the credits axis. When you're not zoomed, the window fills the strip, so drag its top or bottom edge to start.
- **Shift+drag** on the chart draws a box to zoom into. Plain drag pans once you're zoomed in.
- **Shift+scroll** zooms time. **Ctrl/⌘+scroll** zooms height. **Alt+scroll** or a sideways swipe pans. A normal scroll moves the page, unless you're zoomed in on height.
- **Back** undoes zooms. The preset you pick (24h, Week, Month, This year, All) is remembered.
- **Log** switches to a logarithmic scale, so your early career and your billions are both readable on one chart.
- Bars below the chart show money in and out per hour, day, week or month, depending on how far you're zoomed out. Hover for totals. When zoomed in, hovering the balance line lists the individual transactions.

**Ships and loadouts**: the Ships tab lists every ship you own, the one you're flying first, with value,
location (or "in transit"), jump range, cargo and how many modules are engineered. Click a ship to see its modules
grouped as hardpoints, utility mounts, core and optional internals, with engineering shown as e.g. *G5 Long Range · Mass Manager*
(hover for the exact changes).
- **Open in Coriolis** opens the build in a new tab, the same way EDMC's Coriolis plugin does: the Loadout event is
  compressed and put in the link (`coriolis.io/import?data=...`).
- **Open in EDSY** sends the build to EDSY's import page with a form POST. ED Slipstream serves a tiny page that submits it
  for you, because EDSY's import takes a POST rather than a link.
- **Copy loadout** and **Download .json** give you the raw Loadout JSON, which both sites accept in their **Import** box.
  Use these if a site changes how links work, or if you want to keep a build.
- The game only writes a ship's full loadout while you're in it. A ship you haven't flown since ED Slipstream started
  watching shows **no loadout yet**; switch to it in the shipyard and it fills in. The fleet itself comes from the
  shipyard (StoredShips), so ships are added, moved, renamed and removed as you buy, swap, transfer and sell, and a
  ship you lost or sold elsewhere drops off the list at your next shipyard visit.

**Live journal log**: the Log tab shows each journal event as it happens (a bounty, a jump, a docking
request, chat, anything the game writes), newest at the top. Click a line to see the full event.
- The log shows the newest lines that match your filters, **including earlier play sessions**. If the filters are strict, it
  keeps reaching back until it has enough matching lines (or runs out). Choose how many with **Keep N lines** (100 to 2000).
- Lines are recorded while ED Slipstream runs, and it catches up on anything the game wrote while it was closed. The very
  first time, an empty log is seeded from your three most recent journal files. Older history is not replayed, which keeps
  the first import fast.
- **Filters** opens a panel with a chip per group (Combat, Travel, Money & trade, ...). Click a chip to hide or show the
  whole group, or open a group to tick individual events. **Save as default** stores your filters and line count on this
  PC, so the log looks the same next time (and on a phone or tablet using the dashboard). **Built-in defaults** hides chatty
  events such as Music and ReceiveText. **Revert to saved** undoes unsaved changes. Search is for the moment and is not saved.
- The **Overview** shows the latest 12 matching lines, using the same filters, with a link to the full log.
- **Pause** freezes the view while you read. **Show older entries** loads more history.
- The newest 20,000 lines are kept. A few bulky snapshots (Statistics, Materials, Market, ...) are not stored.

**Landing pad**: the diagram appears when docking is granted at Coriolis, Orbis, Ocellus, asteroid
and similar starports, or at a fleet carrier. It disappears when you dock. If the diagram looks mirrored
compared with what you see in game, press **Flip**; the setting is remembered. The pad layouts come from
the EDMC [LandingPad](https://github.com/bgol/LandingPad) plugin by bgol.

---

## For the curious: how it's built

```
edslipstream/
  journal.py      reads Journal.*.log incrementally; remembers a byte offset per file
  livefiles.py    watches Status.json / Cargo.json (the game rewrites these constantly)
  db.py           SQLite schema; bump SCHEMA_VERSION to trigger an automatic rebuild
  carriercalc.py  the fleet-carrier trade calculator and its Discord messages
  pricebook.py    latest commodity prices per station, from Market.json
  eventlog.py     the live journal log: event groups, saved filters, log queries
  shipdata.py     readable module names, and the Coriolis / EDSY export encoders
  features/       one module per feature; each says which journal events it handles
    carrier.py      fleet carrier status, ledger, orders
    commander.py    sessions, location, ship, docking, cargo
    ledger.py       wallet movements + earnings
    missions.py     missions and the massacre stack tracker
    ships.py        your fleet: locations, transfers, renames, latest loadout per ship
  queries.py      the questions the dashboard asks the database (incl. the hourly ledger series)
  server.py       tiny local web server + JSON API (only reachable from this PC by default)
  web/            the dashboard: plain HTML/CSS/JS, no build step
    ledgerchart.js  the zoomable credits chart (hand-built SVG, no chart library)
tests/            automated tests with generated journals
```

A feature is a function decorated with the journal event it cares about:

```python
@on("Bounty")
def bounty(ctx, e):
    add_earning(ctx, e, "Bounties", e["TotalReward"])
```
Lines for events nobody handles are skipped without being parsed during the history import, which is a big part of why it is fast. Once the import is done, every new line is also copied into the live log.

To run the tests: `python -m unittest discover -s tests -t .`

For development without EDMC, `python -m edslipstream --journal-dir <folder>` runs the same code on its own (options: `--port`, `--no-browser`, `--keep-running`, `--rebuild`, `--db`). That is not a supported way to use it: there are no Frontier readings and nothing is shared with Inara, EDSM or EDDN.

## Roadmap

1. **Combat stats**: bounties and bonds over time, per system and per faction.
2. **Materials and market**: material inventory with caps, last-visited market prices.
3. **Discord presence**: optional rich presence (needs one small extra package).
4. **On-foot (Odyssey)**: suits, weapons, on-foot missions.
