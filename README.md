# Agentic Smart-Shipyard Production Planning on Azure — Reference Architecture

Reference architecture for **Case Study 11: Agentic Smart-Shipyard Production Planning for an Asian Shipbuilder**.

Production-planning agents keep a living yard schedule across docks, blocks and subcontractors, negotiate work-package timing with 200 subcontractor agents, replan around design changes and weather, and sequence welding and painting within skill and safety constraints. The control tower receives ranked options, **planners commit every schedule change**, and **safety-critical permits stay human-issued**.

**In one minute**

- Five specialised agents and a control-tower orchestrator run on Microsoft Foundry. Each agent's autonomy level (L2–L4) is enforced by identity, gateway policy and approval gates.
- Agents propose; a planner's delegated token is the only way to commit a schedule change. Permits are issued by people only.
- Data stays where it belongs: design data in per-client enclaves, workforce data in-country, and subcontractor exchange limited to work-package fields.
- 200 subcontractors join through the open A2A protocol behind one AI gateway (API Management), with fair-dealing controls and WORM records.
- Deterministic solvers and ML models compute the plan; LLM agents explain and negotiate. A ledger, WORM storage and traces make every decision auditable.

## Files

| File | Contents |
|---|---|
| `Case11_Smart_Shipyard_Azure_Architecture.drawio` | Architecture diagram with English labels (the subject of this README) |
| `Case11_Smart_Shipyard_Azure_Architecture_JA.drawio` | The same diagram with Japanese labels |
| `README.md` / `README_JA.md` | This document in English and Japanese |

Open the `.drawio` files with draw.io Desktop, the Draw.io Integration extension for Visual Studio Code, or app.diagrams.net.

## 1. Scenario at a glance

- **Customer** — a major Asian shipbuilder with a multi-year backlog of LNG carriers and alternative-fuel vessels worth more than USD 30 billion.
- **Bottleneck** — welder shortages, coordination with 200 subcontractors, and block-assembly sequencing that planners rework nightly by hand. Design changes ripple through thousands of activities.
- **Value at stake** — each week of slippage is worth USD 5–10 million per hull; 15% lower subcontractor friction on USD 1.5 billion of annual subcontract spend saves over USD 200 million.
- **Data residency** — vessel design and client data stay in per-client enclaves, subcontractor exchange is limited to work-package fields, and yard workforce data stays in-country.
- **Success measures** — dock schedule adherence up 10 points, subcontractor idle/overtime cost down 15%, design-change replanning from days to hours, and on-time delivery across the backlog.

### Agents

| Agent | Owns end-to-end | Autonomy | Runs in |
|---|---|---|---|
| Control-Tower Orchestrator | Triggers re-planning, coordinates the five agents, routes ranked options to people and waits for their decisions | No decision authority of its own | Shared landing zone |
| Yard Schedule Agent | Living block / dock / quay schedule, conflict detection, ranked options | L2 – recommend; planners commit | Shared landing zone |
| Delivery Risk Agent | Milestone risk per hull and recovery proposals | L2 – recommend | Shared landing zone |
| Subcontractor Negotiation Agent | Work-package windows agreed with 200 subcontractor agents over A2A | L3 – acts within contract terms | Shared landing zone |
| Skill & Safety Sequencing Agent | Sequencing of hot work and certifications | L3 – acts within safety rules; safety team gates | In-country region |
| Design-Change Impact Agent | Propagation of change orders through affected activities, docks and work packages | L4 – autonomous impact analysis | Per-client enclave |

## 2. Architecture overview

The diagram is organised into seven zones. Each zone is a trust and data-residency boundary, not only a visual group.

| Zone | Main components | Why it is separate |
|---|---|---|
| Shipyard on-premises (each yard) | Yard MES, 4D planning system (system of record), Permit-to-Work (PTW), HR and training records, PLM / CAD, yard edge on Azure IoT Operations; connected to Azure over ExpressRoute | Systems of record stay where they are. Agents work with them through APIs and events instead of replacing them. |
| Azure — shared control-tower landing zone (primary APAC region) | Foundry Agent Service (orchestrator and three agents), API Management as the AI gateway, Event Hubs, yard integration APIs on Azure Functions, solver and simulation jobs on Container Apps, Azure Machine Learning, Azure Maps Weather, Cosmos DB, SQL Database ledger, immutable Blob Storage, Front Door with WAF | One control tower for all hulls and docks. It holds only operational and minimised data. |
| Azure — in-country region (one per yard country) | Skill & Safety Sequencing Agent, workforce and certification database, safety knowledge base, regional model deployment | Workforce data and its processing stay in the country. Where there is no Azure region, Azure Local with Azure Arc is used. |
| Azure — per-client enclaves (one per ship owner or hull contract) | Design-Change Impact Agent, design and client data (ADLS Gen2), per-client knowledge index, enclave model deployment, Key Vault Managed HSM | Each owner's design data is isolated in a dedicated subscription with its own keys. |
| Microsoft 365 and Microsoft Fabric (SaaS) | Teams / Microsoft 365 Copilot for the control-tower conversation, Power BI dashboards, Fabric OneLake and Real-Time Intelligence | Where planners work, with analytics on live and historical data. |
| Subcontractor ecosystem (external) | 200 subcontractor agents on their own platforms, partner identities | Outside the trust boundary. Exchange is limited to work-package fields. |
| Governance, security and evaluation (cross-cutting) | Microsoft Entra ID and Entra Agent ID, Foundry Control Plane, Azure Monitor and Application Insights, Microsoft Purview, Microsoft Defender for Cloud, Azure Policy, private networking | Applied in the same way to every zone. |

## 3. End-to-end flows

The numbered circles in the diagram correspond to these flows.

| # | Flow | What happens |
|---|---|---|
| ① | Live progress | MES events and yard-edge telemetry (welding, painting, block tracking) stream into Event Hubs through its Kafka endpoint. Fabric Real-Time Intelligence keeps the live view and history, and the orchestrator reacts to events that can affect the schedule. |
| ② | Design change | A change order from PLM / CAD lands in the owner's enclave. The Design-Change Impact Agent analyses it with that enclave's own knowledge index and model deployment, and returns only an impact delta — activity IDs, durations, resource and dock needs — to the orchestrator. |
| ③ | Re-plan | The orchestrator asks the Yard Schedule Agent for conflict-free options, runs solver and Monte Carlo what-ifs, gets milestone risk per hull from the Delivery Risk Agent, and checks weather windows with Azure Maps Weather. |
| ④ | Skill and safety sequencing | Hot work and certifications are sequenced in the yard's country. The agent sees pseudonymised worker IDs only, and the safety team approves the sequence. |
| ⑤ | Subcontractor negotiation | The Subcontractor Negotiation Agent agrees work-package windows with subcontractor agents over A2A, through API Management and Front Door with WAF, within contract terms. Anything outside the contract envelope goes to a planner. |
| ⑥ | Commit | Ranked options appear in Teams / Microsoft 365 Copilot (adaptive cards) and Power BI. When a planner approves, the orchestrator calls the Schedule Commit API with the planner's delegated token. The change is written to the 4D planning system and MES, and recorded in the ledger. |
| ⑦ | Permits | Safety-critical permits are issued by named safety officers in the PTW system. Agents only read permit status. |

## 4. Key design points

### 4.1 Agents propose, people commit — enforced by identity, not by prompts

- The **Schedule Commit API** is the only write path to the schedule, and it accepts only a planner's delegated (on-behalf-of) token. In such a token the subject is the user and the actor is the agent identity, so every change records both who approved it and which agent carried it out.
- Agent identities have **no write scope** on the schedule. The Skill & Safety Sequencing Agent has **read-only** access to PTW, so permits can only be issued by people.
- Waiting for an approval is a durable step in the orchestration. Approvals and timed waits can last hours, days or weeks without consuming compute.

### 4.2 Every autonomy level is backed by a concrete control

| Level | Agent | May do without approval | Enforced by |
|---|---|---|---|
| L4 | Design-Change Impact | Full impact analysis of a change order | Runs inside the client enclave; read-only on design data; output limited to the impact-delta schema |
| L3 | Subcontractor Negotiation | Agree work-package windows inside the contract envelope | Contract envelope checked by gateway policies and agent guardrails; anything outside goes to a planner; every offer stored in WORM storage |
| L3 | Skill & Safety Sequencing | Sequence hot work and certifications within safety rules | Safety-team approval gate; rules come from the safety knowledge base; no write access to PTW |
| L2 | Yard Schedule, Delivery Risk | Recommend ranked options | No write scope; the commit gate |

Runtime guardrails in **Foundry Control Plane** add a second layer. Intervention points across user input, tool calls, tool responses and outputs can detect and block PII, indirect prompt injection, task misalignment, prohibited actions and content risks.

### 4.3 Data residency by placement, data minimisation at every boundary

| Data class | Where it lives | What may leave | How it is enforced |
|---|---|---|---|
| Vessel design and client data | Per-client enclave: dedicated subscription, customer-managed keys in Key Vault Managed HSM, private endpoints only, enclave model deployment | Impact deltas only — no drawings or client data | Network isolation; Azure Policy (CMK required); Microsoft Purview sensitivity labels and DLP |
| Yard workforce data | In-country region with a regional model deployment (Azure Local with Azure Arc where there is no Azure region) | Pseudonymised IDs and sequencing results | Regional deployment types for in-country inference; Azure Policy for allowed regions and deployment types |
| Subcontractor exchange | Shared landing zone, behind the AI gateway | Work-package fields only: WP ID, scope summary, window, quantities, zone, prerequisites, status | JSON-schema validation of request and response bodies with the API Management `validate-content` policy; one gateway product per subcontractor |
| Operational schedule data | Shared landing zone | — | Private endpoints, Azure RBAC, Microsoft Entra ID |

The model deployment type determines where inference is processed, and Azure Policy can restrict which deployment types are allowed. That is why the diagram assigns a deployment type to each data class instead of using one model endpoint for everything.

### 4.4 Durable, event-driven orchestration

- The orchestrator is built with **Microsoft Agent Framework** and runs as a **Foundry hosted agent**: custom code packaged as a container that Foundry runs with a managed endpoint, scaling and identity, in per-session VM-isolated sandboxes.
- **Durable Task Scheduler**, used through the Durable Task extension for Agent Framework, provides persistent sessions, checkpointed multi-agent orchestration and recovery from failures. A negotiation or approval that spans several days survives restarts.
- Re-planning is triggered by events — MES and IoT events, change orders, weather alerts — instead of a manual nightly rework.

### 4.5 Solvers optimise; LLM agents reason, explain and negotiate

- Block sequencing and dock allocation are computed by **CP-SAT / MILP solver jobs on Azure Container Apps**, with Monte Carlo what-ifs for uncertainty. Milestone-risk forecasts come from **Azure Machine Learning** models.
- LLM agents frame the problem, call these tools, explain trade-offs to planners and negotiate with subcontractors. Because the numbers come from deterministic tools, results are reproducible and explainable.

### 4.6 One AI gateway for models, tools and agents

- **API Management** is the single gateway for LLM traffic (token limits and logging), for the yard integration tools exposed over MCP, and for A2A agent APIs. For A2A, it mediates JSON-RPC operations to the agent backend, applies policies, exposes the agent card and, with Application Insights, adds OpenTelemetry GenAI attributes such as the agent ID.
- Foundry Control Plane needs an AI gateway for its advanced governance features; in this design, API Management plays that role.
- **Front Door with WAF** is the only public entry point. Everything else is reached through private endpoints.

### 4.7 A fair and isolated subcontractor ecosystem

- Subcontractors keep their own agent platforms. A2A is an open protocol, Microsoft Agent Framework can wrap any A2A-compliant endpoint as an agent, and API Management governs the traffic in both directions.
- Each subcontractor has its own partner identity (Entra External ID / B2B, OAuth client credentials plus mTLS), its own gateway product and quota, and separate negotiation threads.
- Fair dealing: the same rules and data views for every subcontractor, every offer and counter-offer kept in WORM storage, and periodic evaluation of outcomes for fairness.

### 4.8 Evidence and auditability built in

- **Ledger tables in Azure SQL Database** keep a tamper-evident schedule history (proposal → approver → commit). Database digests and verification provide evidence if data is tampered with.
- **Immutable Blob Storage (WORM)** keeps class-society evidence and negotiation records. While a retention policy or legal hold applies, the data can't be modified or deleted.
- **OpenTelemetry traces** in Azure Monitor and Application Insights cover every agent step, tool call and A2A message. They are linked to ledger entries by run ID, so each decision can be replayed.

### 4.9 Identity and zero-trust networking

- **Microsoft Entra Agent ID** gives every agent its own identity with owners and sponsors, so each agent has a named accountable person — for example, the Head of Yard Safety for the Skill & Safety Sequencing Agent. Conditional Access applies to agents, and PIM controls privileged access for people.
- Hub-spoke VNets, private endpoints, egress control with Azure Firewall and Agent Service private networking (bring-your-own VNet) keep traffic off the public internet. Yards connect over ExpressRoute.

### 4.10 The control tower lives where planners already work

- Planners review ranked options and approve, reject or ask for alternatives in **Teams / Microsoft 365 Copilot** through adaptive cards. Agents built in Foundry can be published to Teams and Microsoft 365 Copilot.
- **Power BI** dashboards on **Microsoft Fabric** show dock adherence, subcontractor cost variance and delivery risk per hull from the same live data that drives the agents.

## 5. Advantages

### 5.1 Contribution to business outcomes

| Target | How the architecture contributes |
|---|---|
| Dock schedule adherence +10 points | The schedule is updated continuously from live MES and IoT events. Conflicts are detected as they appear, and solver-backed ranked options let planners decide during the shift instead of reworking the schedule overnight. |
| Subcontractor idle / overtime cost −15% | As soon as the plan changes, work-package windows are renegotiated with 200 subcontractors in parallel over A2A, so crews are not left waiting or pushed into overtime. |
| Design-change replanning from days to hours | L4 impact analysis inside the client enclave feeds the re-plan automatically. People review ranked options instead of rebuilding the schedule by hand. |
| On-time delivery across the backlog | Milestone-risk forecasts per hull and weather-aware recovery proposals surface slippage early, while there is still dock time to recover. |

### 5.2 Architectural advantages

- **Safety and accountability by construction** — the commit gate, read-only PTW access and human-issued permits are enforced through identities and APIs, not through instructions in a prompt. Every agent has a named accountable person.
- **Sovereignty without fragmentation** — one control tower serves every yard, client and subcontractor while each data class stays in its enclave or country. Boundaries are crossed only through small, explicit contracts: impact deltas, pseudonymised IDs and work-package fields.
- **Open ecosystem** — with the open A2A protocol, 200 subcontractors keep their own agent stacks; none of them has to be onboarded to the yard's platform.
- **Explainable, reproducible decisions** — deterministic solvers and ML models produce the numbers, and LLM agents explain them. The ledger, WORM storage and traces make every decision auditable for owners and class societies.
- **Managed services, low operational load** — Foundry Agent Service, API Management, Event Hubs, Fabric and Durable Task Scheduler are managed services, and hosted agents scale to zero with stateful resume.
- **Autonomy raised step by step** — every agent can start at "recommend only"; autonomy is raised one agent at a time as continuous evaluation, red-teaming results and the audit trail build confidence.
- **Model choice per data class** — global deployments where the data allows it, and regional or enclave deployments where workforce or client data requires it.

## 6. Assumptions and open points

- **Regions and models** — for each yard country, confirm that the required models are available with a regional deployment type. Where there is no Azure region, validate which services and models can run on Azure Local with Azure Arc.
- **Preview features** — some capabilities used here, such as parts of Foundry Control Plane and Foundry IQ, are in preview. Confirm general availability before production use.
- **Orchestrator hosting** — the Durable Task extension supports hosting on Azure Functions and on your own compute. Validate running it inside a Foundry hosted agent in a proof of concept, or host the durable orchestrator on Azure Functions Flex Consumption or Container Apps.
- **A2A binding** — API Management supports only JSON-RPC-based A2A agent APIs, so agree on the JSON-RPC binding with subcontractors.
- **Licensing** — extending Microsoft Entra security features such as Conditional Access to agents requires Microsoft Agent 365.
- **System integration** — MES, 4D planning and PTW vendors need to provide APIs or adapters for the MCP tools. PTW integration is read-only by design.
- **Scope** — this is a reference architecture. Sizing, SKUs, disaster recovery and cost require a separate detailed design.

## 7. How to read the diagram

| Element | Meaning |
|---|---|
| Lavender tile with an L2 / L3 / L4 badge | Agent and its autonomy level (amber L2, blue L3, green L4) |
| Orange tiles at the top | People: the safety team and yard planners |
| Dark numbered circles | End-to-end flows ①–⑦ in section 3 |
| Grey solid line | Data, events and tool calls |
| Purple solid line | Agent-to-agent (workflow, A2A) |
| Blue solid line | Model, knowledge and tool calls (LLM, MCP) |
| Orange dashed line | Human approval or human action |
| Green dashed line | Minimised data (pseudonymised, delta only) |

Zone colours: grey dashed for on-premises and external parties, orange dashed for the in-country region, blue for the shared landing zone, stacked purple for the per-client enclaves, teal for Microsoft 365 and Fabric, and a grey band for cross-cutting governance.

Icons come from the Azure icon library built into draw.io. On-premises systems and services that have no icon in that library (for example, Microsoft Purview, Microsoft Fabric and Microsoft Teams) are shown as labelled tiles with a coloured bar.

## 8. References

- [What is Microsoft Foundry Agent Service?](https://learn.microsoft.com/en-us/azure/foundry/agents/overview)
- [Hosted agents in Foundry Agent Service](https://learn.microsoft.com/en-us/azure/foundry/agents/concepts/hosted-agents)
- [What is Microsoft Foundry Control Plane?](https://learn.microsoft.com/en-us/azure/foundry/control-plane/overview)
- [What is Foundry IQ?](https://learn.microsoft.com/en-us/azure/foundry/agents/concepts/what-is-foundry-iq)
- [Deployment types for Microsoft Foundry Models](https://learn.microsoft.com/en-us/azure/foundry/foundry-models/concepts/deployment-types)
- [Durable Task extension for Microsoft Agent Framework](https://learn.microsoft.com/en-us/azure/durable-task/sdks/durable-agents-microsoft-agent-framework)
- [A2A agent service — Microsoft Agent Framework](https://learn.microsoft.com/en-us/agent-framework/integrations/by-component/agent-services/a2a)
- [Import an A2A agent API — Azure API Management](https://learn.microsoft.com/en-us/azure/api-management/agent-to-agent-api)
- [validate-content policy — Azure API Management](https://learn.microsoft.com/en-us/azure/api-management/validate-content-policy)
- [What is Microsoft Entra Agent ID?](https://learn.microsoft.com/en-us/entra/agent-id/what-is-microsoft-entra-agent-id)
- [Agent identities in Microsoft Entra Agent ID](https://learn.microsoft.com/en-us/entra/agent-id/agent-identities)
- [Ledger documentation — Azure SQL](https://learn.microsoft.com/en-us/azure/azure-sql/database/ledger-landing?view=azuresql)
- [Immutable storage for blob data — Azure Storage](https://learn.microsoft.com/en-us/azure/storage/blobs/immutable-storage-overview)
- [Get Tropical Storm Forecast — Azure Maps Weather](https://learn.microsoft.com/en-us/rest/api/maps/weather/get-tropical-storm-forecast?view=rest-maps-2026-01-01)
- [What is Azure IoT Operations?](https://learn.microsoft.com/en-us/azure/iot-operations/overview-iot-operations)
- [Azure architecture icons](https://learn.microsoft.com/en-us/azure/architecture/icons/)

_Last updated: 2026-10-26_
