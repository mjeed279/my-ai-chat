# MY AI — Decepticon Security Lab Integration

Status: **planned / documentation added; not deployed or connected yet**  
Upstream: https://github.com/BitterSecurity/Decepticon  
License: Apache-2.0 (verify upstream notices and bundled dependency licenses before redistribution)

## Purpose

Add Decepticon as an optional, separately hosted security-testing subsystem for MY AI. MY AI remains the control plane and user interface; Decepticon runs its own agent runtime and isolated Kali sandbox.

This is not embedded in the Cloudflare Worker and must never execute offensive tools inside the public MY AI web page or Worker runtime.

## Verified upstream facts

- Decepticon describes 16 specialist agents and Red/Blue workflows.
- Its upstream README reports 102/104 (98.08%) on the XBOW validation benchmark. This is the project's reported benchmark result, not a guarantee of real-world coverage.
- The current OSS launcher requires Docker with Compose v2 (or a supported compatible container runtime).
- Upstream setup guide lists minimum host requirements of 8 GB RAM and 10 GB free disk; recommended is 16 GB RAM and 20 GB disk.
- The default stack includes LiteLLM, PostgreSQL, Neo4j, LangGraph and a Kali-based sandbox. Specialist services are started on demand.
- Upstream documents an MCP server command: `decepticon mcp serve`.

## MY AI integration architecture

1. **MY AI frontend (GitHub Pages):** show a Security Lab entry as a link/status panel only. Never put provider keys, Decepticon admin credentials, or unrestricted command execution in browser code.
2. **MY AI Cloudflare Worker:** remain the authenticated gateway. It may later proxy narrowly scoped, authenticated requests to the Decepticon API/MCP bridge. Do not add Docker, Kali, exploit execution, or arbitrary shell endpoints to the Worker.
3. **Dedicated Decepticon host:** run the official upstream Docker Compose stack on a separate VM with persistent storage. Keep the management plane and Kali sandbox networks isolated as upstream intends.
4. **MCP bridge (future):** expose only read-oriented functions to MY AI at first: service health, list authorized engagements, read findings, and fetch reports. Any active scan or state-changing action must require a separate explicit user confirmation and a preconfigured scope.
5. **Authentication:** private network or authenticated tunnel, strong per-user access control, TLS, and server-side secrets. Never expose the Decepticon API, Docker socket, Neo4j, PostgreSQL, or Kali ports publicly.
6. **Data handling:** return summaries and sanitized reports to MY AI. Do not sync raw secrets, session tokens, exploit payloads, or unrestricted shell output into chat history.

## Free-hosting assessment (December 2026)

### Candidate: Oracle Cloud Infrastructure Always Free Ampere A1

Oracle's current Always Free allowance lists up to **2 OCPUs and 12 GB RAM** for Ampere A1, plus up to 200 GB combined block-volume storage in the home region. This can meet Decepticon's stated *minimum* RAM/disk figures on paper, but 2 OCPUs may be slow and the 12 GB RAM leaves little headroom versus the recommended 16 GB.

Important limitations:
- A1 capacity is not guaranteed; provisioning can fail with an out-of-capacity message.
- Always Free compute instances can be reclaimed when CPU, network, and (for A1) memory utilization remain below Oracle's stated thresholds for seven days.
- Free-tier eligibility is limited to the home region and the current quotas; exceeding Always Free limits can incur charges on a paid account.
- Oracle requires payment-card details for identity verification during signup; temporary authorization holds may occur.
- Do not deploy until billing safeguards/quotas are reviewed and the instance is explicitly marked Always Free.

Official references:
- https://docs.oracle.com/en-us/iaas/Content/FreeTier/freetier_topic-Always_Free_Resources.htm
- https://www.oracle.com/cloud/free/
- https://github.com/BitterSecurity/Decepticon
- https://github.com/BitterSecurity/Decepticon/blob/main/docs/setup-guide.md

### Not suitable as the Decepticon host

- Cloudflare Workers / Pages: not a Docker host and cannot run the persistent Kali + database + agent stack.
- Alibaba Cloud Shell: temporary interactive shell, not a persistent production VM; do not install the full stack there.
- GitHub Pages: static frontend hosting only.

## Safe rollout plan

### Phase 0 — documentation (this commit)
Record upstream, requirements, architecture, free-hosting option, and security boundary.

### Phase 1 — free VM feasibility
If the user chooses to proceed, provision one Oracle A1 VM only if it is visibly Always Free and available. Confirm 2 OCPUs, 12 GB RAM, and sufficient persistent disk. Set budget/usage alerts and quotas where available. Do not enable paid resources.

### Phase 2 — isolated install
Install Docker Engine and Compose v2, deploy the official Decepticon release, and verify health. Keep all management and sandbox services private. Do not expose the Docker socket or Kali access to the public internet.

### Phase 3 — MY AI read-only integration
Build an authenticated bridge with health, authorized engagement listing, report retrieval, and findings summaries. No arbitrary shell, exploit, lateral movement, persistence, or command execution through MY AI.

### Phase 4 — controlled testing
Test only against a deliberately vulnerable lab target or assets the user owns and has explicit written authorization to assess. Require a scope allowlist, exclusions, time window, and explicit approval before each active engagement.

## Current state

- Decepticon source has **not** been cloned, installed, or run.
- No Oracle VM has been created.
- No MY AI Worker code, secrets, gateway token, or existing model provider configuration has been changed.
- This file is the initial integration record only.
