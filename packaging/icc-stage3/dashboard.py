"""Display-only projection of existing ICC observations. No secrets or network destinations."""
import re

def current(targets, results, counters, previous, events, now, statuses):
    nodes, sites = [], []
    default = ("pending", 0, None, 0)
    for code, target in targets.items():
        lifecycle = target["lifecycle"]
        if lifecycle == "disabled":
            continue
        state, _, last, attempted = results.get(code, default)
        if lifecycle == "active" and state == "pending":
            state = "missing"
        if attempted and now - attempted > 2 * target["interval"] + 10:
            state = "stale"
        values = counters.get(code, {}) if now - attempted <= 2 * target["interval"] + 10 else {}
        desc = statuses.get(state, statuses["missing"])
        common = dict(id=code, name=target["name"], role=target.get("role"), group=target.get("group"),
                      state=state, status=desc[0], level=desc[1], last=last)
        if target["kind"] == "https":
            sites.append(dict(common, http=values.get("http_status"), latency=values.get("http_response_seconds")))
            continue
        values = values if state == "ok" else {}
        prev, _ = previous.get(code, ({}, 0))
        interface = target.get("interface") or prev.get("interface")
        meta = prev.get("interface_meta", {})
        prior_router = next((key for key, n in targets.items() if n.get("address") == target.get("relay_address") and n.get("address")), None)
        def named(metric):
            return [{"id": k[2], "value": v} for k, v in values.items() if isinstance(k, tuple) and k[0] == metric]
        sensors = named("temperature_celsius")
        labels = prev.get("temperature_labels", {})
        for sensor in sensors:
            sensor["name"] = labels.get(sensor["id"]) or sensor["id"]
        link_data = []
        if values:
            for iface, link in list(prev.get("links", {}).items())[:56]:
                if not re.fullmatch(r"[a-zA-Z0-9_.:-]{1,32}", iface):
                    continue
                info = meta.get(iface, {})
                link_data.append({"name": iface, "state": info.get("state"), "speed": info.get("speed"),
                                  "rx": link[0], "tx": link[1], "errors": link[2]+link[3],
                                  "drops": link[4]+link[5]})
        nodes.append(dict(common, kind=target["kind"], via=prior_router, active=lifecycle=="active",
            cpu=values.get("cpu_percent"), ram=values.get("memory_total_bytes"), available=values.get("memory_available_bytes"),
            gpu=max((x["value"] for x in named("gpu_percent")), default=None), uptime=values.get("uptime_seconds"),
            disk=[{"name": x["id"], "size": x["value"],
                   "available": values.get(("filesystem_available_bytes","mount",x["id"]))}
                  for x in named("filesystem_size_bytes")],
            temperature=sensors, cpuHz=values.get("cpu_frequency_hertz"), gpuHz=values.get("gpu_frequency_hertz"),
            gpuWatts=values.get("gpu_power_watts"), links=link_data, wan=interface,
            rx=values.get("receive_bytes_per_second"), tx=values.get("transmit_bytes_per_second"),
            latency=values.get("collection_duration_seconds"),
            services=[{"name": s, "up": values.get(("service_active","unit",s))} for s in target.get("services",[])]
                     + [{"name":"Контейнер Docker · "+ident[:12],"up":1}
                        for ident in prev.get("containers",[]) if values and re.fullmatch(r"[a-f0-9]{64}",ident)],
            tunnels=[{"name": t, "rx": values.get(("tunnel_receive_bytes_total","interface",t)),
                      "tx": values.get(("tunnel_transmit_bytes_total","interface",t))} for t in target.get("tunnels",[])],
            backup=dict(readable=values.get("backup_repository_readable"), last=values.get("backup_last_snapshot_seconds"),
                        smart=named("smart_passed"), standby=named("smart_standby")) if target.get("backup") else None))
    return {"nodes": nodes, "sites": sites,
            "events":[{"name":e["name"],"at":e["at"],"state":e["state"],
                       "status":statuses.get(e["state"],statuses["missing"])[0]}
                      for e in reversed(events[-18:])]}
