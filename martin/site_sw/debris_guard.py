import math

# Debris guard for any orbital assembly (generic, not power-specific).
# Bind as a site program: upload_site_autonomy {"name": ..., "source": <this file>},
# then bind_site_autonomy {"assembly_id": ..., "program_id": "edge-..."}.
#
# Copy-paste block: the helpers dg_num, dg_flag, dg_push and debris_guard are self-contained;
# another step_site can call debris_guard(telem, mem, cmd) and get True back while evading.
#
# Tunables live in mem (set once by the ground or left at defaults):
#   dg_thr          collision_risk_pct at or above which we evade (default 35)
#   dg_jump_t       orbital_debris_t rise between two ticks that counts as a new collision (default 2.0 t)
#   dg_hold         ticks to keep evading after the last trigger (default 3)
#   dg_lower_duty   True -> lower duty_cycle while evading (default False: duty untouched)
#   dg_evade_duty   duty while evading when dg_lower_duty is True (default 0.5)
#   dg_normal_duty  duty otherwise when dg_lower_duty is True (default 1.0)
#   dg_health_min   auto_repair below this health (default 0.8)
# UNKNOWN (not in the docs): what an evasion costs, and the per-tick hit probability behind
# collision_risk_pct. The counters dg_n_*, dg_hloss_* let the ground compare health loss per tick
# while evading against while not evading, if mem can be read back.

DG_HIST_MAX = 8


def dg_num(v, d):
    if v == None:
        return d
    if v == True:
        return 1.0
    if v == False:
        return 0.0
    return v


def dg_flag(v):
    return v == True


def dg_push(lst, x):
    # bounded rolling list (no slicing in the VM subset): rebuild when full
    if lst == None:
        lst = []
    n = len(lst)
    if n < DG_HIST_MAX:
        lst.append(x)
        return lst
    out = []
    i = n - DG_HIST_MAX + 1
    while i < n:
        out.append(lst[i])
        i += 1
    out.append(x)
    return out


def debris_guard(telem, mem, cmd):
    risk = dg_num(telem.get("collision_risk_pct", 0.0), 0.0)
    debris = dg_num(telem.get("orbital_debris_t", 0.0), 0.0)
    health = dg_num(telem.get("health", 1.0), 1.0)
    fault = dg_flag(telem.get("has_active_fault", False))
    conj = dg_flag(telem.get("in_conjunction", False))
    in_transit = dg_flag(telem.get("in_transit", False))

    thr = dg_num(mem.get("dg_thr", 35.0), 35.0)
    jump_t = dg_num(mem.get("dg_jump_t", 2.0), 2.0)
    hold = dg_num(mem.get("dg_hold", 3), 3)
    hmin = dg_num(mem.get("dg_health_min", 0.8), 0.8)
    hold_left = dg_num(mem.get("dg_hold_left", 0), 0)
    last_debris = mem.get("dg_last_debris", None)
    last_health = mem.get("dg_last_health", None)
    was_evading = dg_flag(mem.get("dg_evading", False))

    # trigger: risk at/above threshold, a debris jump since last tick, or a declared conjunction
    jump = False
    if last_debris != None:
        if debris - last_debris > jump_t:
            jump = True
    trigger = risk >= thr or jump or conj
    if trigger:
        hold_left = hold
        mem["dg_triggers"] = dg_num(mem.get("dg_triggers", 0), 0) + 1
        if jump:
            mem["dg_jumps"] = dg_num(mem.get("dg_jumps", 0), 0) + 1
    evading = False
    if not in_transit:
        if trigger:
            evading = True
        elif hold_left > 0:
            evading = True
            hold_left = hold_left - 1
    else:
        hold_left = 0
    if evading:
        cmd["evade_conjunction"] = True

    # learning counters: health lost per tick while evading vs not (cost of evading is unknown)
    if last_health != None:
        dh = last_health - health
        if dh < 0:
            dh = 0.0
        if was_evading:
            mem["dg_n_ev"] = dg_num(mem.get("dg_n_ev", 0), 0) + 1
            mem["dg_hloss_ev"] = dg_num(mem.get("dg_hloss_ev", 0.0), 0.0) + dh
        else:
            mem["dg_n_idle"] = dg_num(mem.get("dg_n_idle", 0), 0) + 1
            mem["dg_hloss_idle"] = dg_num(mem.get("dg_hloss_idle", 0.0), 0.0) + dh

    # health / faults
    if fault or health < hmin:
        cmd["auto_repair"] = True

    mem["dg_hold_left"] = hold_left
    mem["dg_last_debris"] = debris
    mem["dg_last_health"] = health
    mem["dg_evading"] = evading
    mem["dg_h_debris"] = dg_push(mem.get("dg_h_debris", None), debris)
    mem["dg_h_risk"] = dg_push(mem.get("dg_h_risk", None), risk)
    return evading


def step_site(telem, mem):
    cmd = {}
    evading = debris_guard(telem, mem, cmd)
    if dg_flag(mem.get("dg_lower_duty", False)):
        if evading:
            cmd["duty_cycle"] = max(0.0, min(1.5, dg_num(mem.get("dg_evade_duty", 0.5), 0.5)))
        else:
            cmd["duty_cycle"] = max(0.0, min(1.5, dg_num(mem.get("dg_normal_duty", 1.0), 1.0)))
    return cmd
