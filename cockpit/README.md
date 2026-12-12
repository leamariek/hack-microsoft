# Star Flex bridge console

![Crew and viewscreen](docs/screenshots/cockpit-0030.jpg)

Live stage dashboard for the agent swarm. One Node process, no dependencies.

| | |
|---|---|
| Start | `node server.js` (in this folder) |
| Open | `http://localhost:1213`, full screen (F11), built for 1920x1080 and scaled to any screen |
| Data | read-only `GET` of a status endpoint, every 1.5 s, pushed to the page as server-sent events. Default `http://localhost:1212/status`; set `STATUS_URL` for another one |
| Star Flex | `python3 ground/status.py --port 1214 --db ground/match2.db` (read-only, from the repository root), then `STATUS_URL=http://127.0.0.1:1214/status node server.js` here |
| Files | `server.js` (poller and server), `public/index.html` (the whole console), `public/vendor` (three.js), `public/img` (Earth and Moon textures), `public/fonts` (Roboto Condensed), `data/history.json` (cash per tick, rank readings) |

## What the console shows

- Look: a starship console in flat color blocks on black, two elbow frames, condensed capitals. No glass, glow or gradients.
- Upper frame, the crew: the seven members of the swarm as in `agents/swarm` (Sentinel, Treasurer, Planner, Guard, Flight software, Post-mortem, Stewards). Each is a small colored pixel creature on its own pastel tile, drawn in code on a 28 x 30 grid (`SPECIES` holds the body shape and details, `SKIN` the colors). It bobs, opens its mouth while its decision is fresh, shows dots when its check is due and sleeps until it has decided once. A member running on Fable 5.2 wears the captain's hat. The Guard is a shield that shows a check, pause bars or a cross.
- Lower frame, left: the viewscreen, a real 3D scene with Earth, Moon, every orbit node in Sentinel's color, the planner's flight in the guard's color and our craft on their orbit.
- Lower frame, right: the latest decision with the agent's own reason, the guard's ruling, fleet telemetry, Lea's limits, the ground log.
- Sidebar blocks: tick, launch pad, cash against the floor, rank, orders filed, decisions, and the link to the ground segment (amber when the tick stops, red when the endpoint is silent).

## Where each value comes from

- Everything is taken from `/status` as it is. An empty fleet is shown as empty.
- Collision risk per node and the rank are read from the agents' own text (Sentinel's reasons, the Treasurer's reason), because `/status` has no field for them.
- Cash over time is recorded by this server from the moment it starts. Rings on the cash line are earlier readings quoted by the Treasurer.
- A hold without a guard reason (flight software waiting for Lea's effort level) is shown as waiting, not as a guard ruling.

## Screenshots

Captured from the live console during the match, Star Flex at tick 4,942.

![Cockpit](docs/screenshots/cockpit-0005.jpg)
![Cockpit](docs/screenshots/cockpit-0060.jpg)
