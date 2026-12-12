import math


def step_site(telem, mem):
    # --- read telemetry with defaults; a None value is treated as missing ---
    t_bus = telem.get("bus_temp_k", 290.0)
    if t_bus == None:
        t_bus = 290.0
    health = telem.get("health", 1.0)
    if health == None:
        health = 1.0
    loop_a = telem.get("loop_a_kpa", -1.0)
    if loop_a == None:
        loop_a = -1.0
    loop_b = telem.get("loop_b_kpa", -1.0)
    if loop_b == None:
        loop_b = -1.0
    seu = telem.get("edac_seu_count", 0)
    if seu == None:
        seu = 0
    risk = telem.get("collision_risk_pct", 0.0)
    if risk == None:
        risk = 0.0
    debris = telem.get("orbital_debris_t", 0.0)
    if debris == None:
        debris = 0.0
    cme = telem.get("cme_eta_ticks", -1)
    if cme == None:
        cme = -1
    flare = telem.get("flare_active", False) == True
    sel = telem.get("sel_latched", False) == True
    fault = telem.get("has_active_fault", False) == True
    conj = telem.get("in_conjunction", False) == True
    in_transit = telem.get("in_transit", False) == True

    # --- persistent state (mem is a dict that survives between ticks) ---
    duty = mem.get("duty", 1.0)
    if duty == None:
        duty = 1.0
    duty_max = mem.get("duty_max", 1.25)  # ceiling; overdrive heat grows as duty^2, so keep it modest
    if duty_max == None:
        duty_max = 1.25
    last_seu = mem.get("last_seu", seu)
    if last_seu == None:
        last_seu = seu

    cmd = {}

    # Rule 1: duty controller - step down hard when hot, creep up slowly when cool.
    if t_bus >= 380.0:
        duty = 0.0  # emergency: runaway damage starts at 395 K, shed all load
    elif t_bus >= 340.0:
        duty = duty - 0.25  # near top of nominal band: big cut
    elif t_bus >= 325.0:
        duty = duty - 0.05  # warm: small cut
    elif t_bus < 312.0:
        duty = duty + 0.05  # comfortable margin: creep up
    duty = max(0.0, min(duty_max, duty))

    # Rule 2: solar storm (flare now or CME within 2 ticks) -> safe posture at low duty plus scrub.
    storm = flare or (cme >= 0 and cme <= 2)
    out_duty = duty
    if storm:
        out_duty = min(out_duty, 0.3)
        cmd["edac_scrub"] = True

    # Rule 3: low health -> also cap duty to cut wear while repairs run.
    if health < 0.4:
        out_duty = min(out_duty, 0.5)

    # Rule 4: enable unless shedding everything or in transit.
    cmd["enabled"] = out_duty > 0.0 and not in_transit
    cmd["duty_cycle"] = out_duty

    # Rule 5: freeze guard - heater ramps in below 245 K (freeze damage below 218 K).
    heater = 0.0
    if t_bus < 245.0:
        heater = min(150.0, (245.0 - t_bus) * 6.0)
    cmd["heater_kw"] = heater

    # Rule 6: coolant loop - dual when both healthy, the good loop if one has lost pressure, stow when cold.
    a_ok = loop_a < 0.0 or loop_a >= 120.0  # negative = sensor missing, assume fine
    b_ok = loop_b < 0.0 or loop_b >= 120.0
    if a_ok and b_ok and loop_a >= 0.0 and loop_b >= 0.0:
        if loop_a < 0.5 * loop_b:
            a_ok = False  # loop A dropping relative to B: treat as leaking
        elif loop_b < 0.5 * loop_a:
            b_ok = False
    if t_bus < 250.0:
        loop = "stowed"
    elif a_ok and b_ok:
        loop = "dual"
    elif a_ok:
        loop = "loop_a"
    elif b_ok:
        loop = "loop_b"
    else:
        loop = "dual"  # both low: keep whatever pressure is left circulating
    cmd["coolant_loop"] = loop

    # Rule 7: single-event latch-up -> power-cycle avionics.
    if sel:
        cmd["avionics_power_cycle"] = True

    # Rule 8: SEU counter rising -> EDAC scrub.
    if seu > last_seu:
        cmd["edac_scrub"] = True

    # Rule 9: conjunction or high collision risk (with debris present) -> evade.
    if conj or risk >= 60.0 or (debris > 0.0 and risk >= 30.0):
        cmd["evade_conjunction"] = True

    # Rule 10: active fault or degraded health -> auto repair.
    if fault or health < 0.8:
        cmd["auto_repair"] = True

    # Rule 11: beam target only if the ground has stored one in mem (unverified which node pays).
    target = mem.get("beam_target", None)
    if target != None:
        cmd["power_beam_target_node"] = target

    mem["duty"] = duty
    mem["last_seu"] = seu
    mem["last_t"] = t_bus
    return cmd
