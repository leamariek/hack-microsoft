def step_site(telem, mem):
    # Compute satellite autonomy: thermal governor, power governor, fault handling.
    T = telem.get("bus_temp_k", 290.0)
    cap = max(1.0, telem.get("battery_cap_kwh", 1.0))
    soc = telem.get("battery_kwh", 0.0) / cap
    solar = telem.get("solar_gen_kw", 0.0)
    full = max(1.0, telem.get("full_duty_draw_kw", 190.0))
    base = telem.get("base_draw_kw", 0.0)

    duty = mem.get("duty", 1.0)
    cmd = {}

    # Thermal governor: full duty to 330 K, linear down to zero at 360 K.
    # Junction derate starts at 335 K, runaway damage at 395 K.
    target = clamp((360.0 - T) / 30.0, 0.0, 1.0)
    if T > mem.get("prevT", T) + 2.0:
        target = target * 0.7
    mem["prevT"] = T
    if target < duty:
        duty = max(target, duty - 0.4)
    else:
        duty = min(target, duty + 0.1)

    # Power governor: protect the battery through eclipse.
    if soc < 0.15:
        duty = min(duty, 0.2)
    elif soc < 0.30:
        duty = min(duty, 0.6)
    if solar < 1.0 and soc < 0.5:
        duty = min(duty, max(0.0, (soc - 0.15) * 2.0))

    # Hazards: flares, CME, debris: shed load, scrub, evade.
    if telem.get("flare_active", False):
        duty = min(duty, 0.5)
        cmd["edac_scrub"] = True
    cme = telem.get("cme_eta_ticks", 0)
    if cme > 0 and cme < 3:
        duty = min(duty, 0.3)
        cmd["edac_scrub"] = True
    if telem.get("edac_seu_count", 0) > 0:
        cmd["edac_scrub"] = True
    if telem.get("sel_latched", False):
        cmd["avionics_power_cycle"] = True
    if telem.get("collision_risk_pct", 0.0) > 25.0:
        cmd["evade_conjunction"] = True
    if telem.get("has_active_fault", False) or telem.get("health", 1.0) < 0.98:
        cmd["auto_repair"] = True
        cmd["repair_kw"] = 2.0

    # Cooling and cold protection.
    la = telem.get("loop_a_kpa", 200.0)
    lb = telem.get("loop_b_kpa", 200.0)
    if la < 120.0 and lb >= 120.0:
        cmd["coolant_loop"] = "loop_b"
    elif lb < 120.0 and la >= 120.0:
        cmd["coolant_loop"] = "loop_a"
    elif T > 300.0:
        cmd["coolant_loop"] = "dual"
    else:
        cmd["coolant_loop"] = "loop_a"
    if T < 245.0:
        cmd["heater_kw"] = 20.0

    duty = clamp(duty, 0.0, 1.0)
    mem["duty"] = duty
    cmd["duty_cycle"] = duty
    cmd["enabled"] = True
    return cmd
