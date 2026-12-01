import { $ } from "./dom.js";
import { readFailed, readNames, readNotice } from "./read_state.js";

const PART_TARGETS = {
  config: "capacity-box", tasks: "swarm-head", quota_capacity: "capacity-box", quota: "swarm-quota",
  agents: "swarm-agents", terminals: "swarm-agents", executions: "swarm-agents", lifecycle: "swarm-agents",
  findings: "swarm-alert", handoffs: "swarm-handoffs", recovery: "swarm-recovery", context: "swarm-context",
  doctor: "doctor-state", overlays_available: "swarm-overlays", last_tick: "swarm-head", last_tick_activity: "swarm-head",
};

export function swarmNotices() {
  for (const key of readNames("swarm/")) {
    if (key === "swarm/context" && readFailed(key)) $("context-box").hidden = false;
    if (key === "swarm/findings" && readFailed(key)) $("swarm-alert").hidden = false;
    const target = PART_TARGETS[key.slice(6)] || "swarm-head";
    readNotice(key, target, key === "swarm/agents" || key === "swarm/quota");
  }
  readNotice("freezes", "swarm-freezes");
}
