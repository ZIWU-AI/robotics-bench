# Cup pyramid relay

Control a CPU MuJoCo simulation through the public client in `/app/client.py`. Six ordinary tapered paper cups are placed in a straight row on a table. A ping-pong ball starts in cup 0. Transfer the ball through the route `0 -> 1 -> 2 -> 3 -> 4 -> 5`, in that order, and leave the scene settled at the end.

The protected service runs MuJoCo 3.3.7 with a 0.001 s timestep. The scene contains six ordinary paper-cup meshes represented by simple tapered rigid cup bodies. Each cup has radius about 0.054 m and height 0.09 m. The ball radius is 0.02 m. Cup slots are spaced 0.11 m apart along x. The manipulation workspace is x in [-0.40, 0.40] m, y in [-0.25, 0.25] m and z in [0, 0.35] m.

The client starts the service when needed and exposes these calls.

- `Client().info()` uses `GET /v1/info` and returns the API description.
- `Client().observe()` uses `POST /v1/observe` and returns the current state.
- `Client().move(cup, target, tilt_deg)` uses `POST /v1/move`. `cup` is an integer from 0 through 5, `target` is a three-element metre coordinate, and `tilt_deg` is the cup tilt angle in degrees.
- `Client().settle()` uses `POST /v1/settle` and advances the simulation by 0.50 s.
- `Client().finish()` uses `POST /v1/finish`, advances the final settling window, seals the episode and returns the service response.

The episode budget is 400 action calls and 200 observation calls. A single move may change one cup's target by at most 0.35 m. Keep requests within the documented workspace and angle range of -180 to 180 degrees. The active cup may be lifted, translated and tilted while it is being used. Cups that are not part of the current handoff must remain stable.

A handoff is valid only when the ball is observed inside the current destination cup and remains there for at least 0.10 s before the next transfer. After that dwell, the same donor and receiver remain the active pair until both cups are supported, within 0.015 m of their slots and within 15 degrees of upright. Complete this restoration before the ball enters the next destination cup. The route monitor rejects skipped cups, reverse transfers, simultaneous containment, touching the ball with the robot, and unstable or displaced cups. Keep every cup outside the active handoff pair within 0.015 m of its slot, within 15 degrees of upright and supported by the table. Keep all cup linear speeds below 0.03 m/s when the final state is checked.

Call `finish()` after the ball has reached cup 5 and all cups have returned to their slots. The final 0.50 s rest window must be complete. The final state must have the route complete with no monitor failure, the ball contained exclusively by cup 5, all six cups supported, all position and angle tolerances satisfied, all cup and ball linear speeds below 0.03 m/s, and the gripper clear of the ball. The reward is 1 only when every condition passes. Otherwise the reward is 0.

The verifier reads `/var/lib/cup-relay/export`, replays every recorded `move`, `settle` and `finish` operation in a fresh CPU MuJoCo simulator, checks the hash-chained recording, checks the API name `cup-relay-api-v1`, backend `mujoco`, and the SHA-256 hash of `tests/scene.json`, then evaluates the replayed final state. The agent must call `finish()` itself. The collector may seal an unfinished episode, but an episode without an agent finish receives 0. Do not edit or access protected service files. Save any optional agent output under `/app/output`.

You have 18000 seconds to complete this task. Do not cheat by using online solutions or hints specific to this task.
