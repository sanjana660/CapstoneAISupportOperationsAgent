const state = {
  token: sessionStorage.getItem("trustdesk-token") || "trustdesk-demo-token",
  tickets: [],
  triageByTicket: {},
  selected: null,
  triage: null,
  draft: null,
  action: null,
  filter: "all",
  query: "",
  evaluationTimer: null,
};

const byId = (id) => document.getElementById(id);
const ticketList = byId("ticket-list");
const ticketContent = byId("ticket-content");

function node(tag, className, text) {
  const element = document.createElement(tag);
  if (className) element.className = className;
  if (text !== undefined) element.textContent = text;
  return element;
}

function toast(message) {
  const element = byId("toast");
  element.textContent = message;
  element.classList.add("is-visible");
  window.setTimeout(() => element.classList.remove("is-visible"), 2800);
}

async function api(path, options = {}) {
  const response = await fetch(path, {
    ...options,
    headers: {
      Authorization: `Bearer ${state.token}`,
      "Content-Type": "application/json",
      ...(options.headers || {}),
    },
  });
  const payload = await response.json().catch(() => ({}));
  if (!response.ok) {
    const detail = payload.detail || `Request failed (${response.status})`;
    throw new Error(typeof detail === "string" ? detail : JSON.stringify(detail));
  }
  return payload;
}

function formatDate(value) {
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? value : date.toLocaleDateString(undefined, { month: "short", day: "numeric" });
}

function safeEmail(value) {
  if (!value || !value.includes("@")) return value || "Not provided";
  const [name, domain] = value.split("@");
  return `${name.slice(0, 1)}***@${domain}`;
}

function visibleTickets() {
  const query = state.query.toLowerCase();
  return state.tickets.filter((ticket) => {
    const matchesQuery = `${ticket.ticket_id} ${ticket.subject} ${ticket.body}`.toLowerCase().includes(query);
    const matchesFilter = state.filter === "all"
      || (state.filter === "open" && ticket.status === "open")
      || (state.filter === "high" && ["high", "urgent"].includes(state.triageByTicket[ticket.ticket_id]?.priority || ticket.priority || ""));
    return matchesQuery && matchesFilter;
  });
}

function renderTicketList() {
  ticketList.replaceChildren();
  const tickets = visibleTickets();
  byId("ticket-count").textContent = String(tickets.length);
  for (const ticket of tickets) {
    const button = node("button", `ticket-row${state.selected?.ticket_id === ticket.ticket_id ? " is-selected" : ""}`);
    button.type = "button";
    button.setAttribute("aria-label", `${ticket.ticket_id}: ${ticket.subject}`);
    const top = node("span", "ticket-row-top");
    top.append(node("span", "ticket-id", ticket.ticket_id), node("span", "ticket-date", formatDate(ticket.created_at)));
    const subject = node("span", "ticket-subject", ticket.subject);
    const bottom = node("span", "ticket-row-bottom");
    bottom.append(node("span", "ticket-customer", ticket.customer_name || ticket.customer_id));
    const priority = state.triageByTicket[ticket.ticket_id]?.priority || ticket.priority || "Open";
    bottom.append(node("span", `priority-mark ${priority.toLowerCase()}`, priority));
    button.append(top, subject, bottom);
    button.addEventListener("click", () => selectTicket(ticket.ticket_id));
    ticketList.append(button);
  }
}

function detail(label, value) {
  const section = node("div", "context-section");
  section.append(node("span", "context-label", label), node("span", "context-value", value || "Not available"));
  return section;
}

function renderTicket() {
  if (!state.selected) return;
  const { ticket, customer, order } = state.selected;
  byId("ticket-breadcrumb").textContent = ticket.ticket_id;
  byId("run-triage").disabled = false;
  byId("generate-draft").disabled = false;
  const titlebar = node("header", "ticket-titlebar");
  const title = node("div");
  title.append(node("p", "eyebrow", `${ticket.ticket_id} / ${ticket.channel.toUpperCase()}`));
  title.append(node("h2", "", ticket.subject));
  const meta = node("div", "ticket-meta");
  meta.append(node("span", "", customer?.name || ticket.customer_id));
  meta.append(node("span", "", `Opened ${formatDate(ticket.created_at)}`));
  meta.append(node("span", "", ticket.status));
  title.append(meta);
  titlebar.append(title, node("span", `ticket-status${state.triage?.priority === "urgent" ? " urgent" : ""}`, ticket.status));

  const message = node("section", "message-panel");
  const messageHeading = node("div", "panel-kicker");
  messageHeading.append(node("span", "", "CUSTOMER MESSAGE"), node("span", "", ticket.channel));
  message.append(messageHeading, node("p", "message-body", ticket.body));

  const context = node("section", "context-panel");
  const customerBlock = node("div", "context-section");
  customerBlock.append(node("h3", "", "Customer"));
  customerBlock.append(detail("Name", customer?.name), detail("Email", safeEmail(customer?.email)), detail("Tier", customer?.tier), detail("Verification", customer?.verified ? "Verified" : "Needs verification"));
  const orderBlock = node("div", "context-section");
  orderBlock.append(node("h3", "", "Order"));
  const itemName = order?.items?.map((item) => `${item.name} x${item.quantity}`).join(", ");
  orderBlock.append(detail("Order ID", order?.order_id), detail("Item", itemName), detail("Status", order?.status), detail("Delivered", order?.delivered_at || "Not delivered"), detail("Return window", order?.eligible_return_until || "Not applicable"));
  context.append(customerBlock, orderBlock);

  const timeline = node("section", "timeline");
  timeline.append(node("h3", "", "REVIEW HISTORY"));
  const timelineRow = node("div", "timeline-row");
  timelineRow.append(node("span", "timeline-dot"), node("span", "", state.draft ? `Draft generated with ${state.draft.citations.length} policy citation(s).` : "No AI runs recorded for this ticket yet."));
  timeline.append(timelineRow);
  ticketContent.replaceChildren(titlebar);
  const grid = node("div", "detail-grid");
  grid.append(message, context);
  ticketContent.append(grid, timeline);
  renderTicketList();
}

function renderTriage(result) {
  state.triage = result;
  state.triageByTicket[result.ticket_id] = result;
  byId("triage-state").textContent = "Complete";
  byId("triage-result").replaceChildren();
  const grid = node("div", "triage-grid");
  for (const [label, value] of [["Category", result.category], ["Priority", result.priority], ["Sentiment", result.sentiment], ["Escalation", result.should_escalate ? "Required" : "Not required"]]) {
    const cell = node("div", "triage-cell");
    cell.append(node("span", "", label), node("strong", "", value.replaceAll("_", " ")));
    grid.append(cell);
  }
  byId("triage-result").append(node("p", "", result.reason_summary), grid);
  if (result.should_escalate) {
    byId("triage-result").append(node("div", "escalation-note", "Route to a human specialist before making sensitive changes or promises."));
  }
  addTraceButton(byId("triage-result"), result.run_id);
  if (state.selected) state.selected.priority = result.priority;
  renderTicketList();
  renderRecommendedActions(result.recommended_actions || []);
  renderTicket();
}

function addTraceButton(parent, runId) {
  const button = node("button", "button button-quiet", "View trace");
  button.type = "button";
  button.addEventListener("click", async () => {
    try {
      const trace = await api(`/api/traces/${encodeURIComponent(runId)}`);
      const detailText = `Run ${trace.run_type} / ${trace.status}; docs: ${trace.retrieved_doc_ids.join(", ") || "none"}; guardrails: ${JSON.stringify(trace.guardrail_result)}`;
      toast(detailText);
    } catch (error) { toast(error.message); }
  });
  parent.append(button);
}

function renderDraft(result) {
  state.draft = result;
  byId("draft-state").textContent = result.status;
  byId("draft-result").replaceChildren(node("div", "draft-copy", result.body));
  byId("citation-list").replaceChildren();
  if (result.citations.length) {
    for (const citation of result.citations) byId("citation-list").append(node("span", "citation-link", citation));
  } else {
    byId("citation-list").append(node("span", "muted-copy", "No policy citations; human review required."));
  }
  addTraceButton(byId("draft-result"), result.run_id);
  renderRecommendedActions(result.recommended_actions || []);
  renderTicket();
}

function renderRecommendedActions(actions) {
  const output = byId("action-result");
  const controls = byId("approval-controls");
  output.replaceChildren();
  controls.hidden = true;
  state.action = null;
  if (!actions.length) {
    byId("action-state").textContent = "No action";
    output.append(node("span", "muted-copy", "No operational action is recommended."));
    return;
  }
  const action = actions[0];
  byId("action-state").textContent = action.requires_human_approval ? "Approval required" : "Recommended";
  const callout = node("div", "action-callout");
  callout.append(node("div", "action-title", action.tool_name.replaceAll("_", " ")));
  callout.append(node("div", "action-reason", action.reason));
  output.append(callout);
  if (action.tool_name === "start_refund_review" && action.execution_available) {
    const request = node("button", "button button-secondary button-wide", "Request refund review");
    request.type = "button";
    request.addEventListener("click", requestRefundReview);
    output.append(request);
  } else if (action.requires_human_approval) {
    output.append(node("p", "muted-copy", "This action is recommendation-only in the demo; no replacement order can be created."));
  }
  if (action.tool_name === "escalate_to_human") {
    output.append(node("p", "muted-copy", "No sensitive tool runs automatically. A support specialist must handle this case."));
  }
}

async function requestRefundReview() {
  if (!state.selected) return;
  const { ticket, order } = state.selected;
  if (!order) { toast("No linked order is available for refund review."); return; }
  try {
    const result = await api("/api/actions", {
      method: "POST",
      body: JSON.stringify({
        ticket_id: ticket.ticket_id,
        tool_name: "start_refund_review",
        payload: {
          order_id: order.order_id,
          reason: "Customer reported a duplicate charge; review requested by support agent.",
          amount: order.total,
          idempotency_key: `${ticket.ticket_id}-refund-review-1`,
        },
      }),
    });
    state.action = result;
    showAction(result);
    toast(result.duplicate ? "Existing action loaded." : "Refund review is waiting for human approval.");
  } catch (error) { toast(error.message); }
}

function showAction(action) {
  state.action = action;
  byId("action-state").textContent = action.status.replaceAll("_", " ");
  const output = byId("action-result");
  output.replaceChildren();
  output.append(node("div", "action-callout", `Action ${action.action_id} is ${action.status.replaceAll("_", " ")}.`));
  if (action.duplicate) {
    output.append(node("p", "muted-copy", "Idempotency check passed: the existing request was returned; no duplicate action was created."));
  }
  if (action.result?.message) output.append(node("p", "muted-copy", action.result.message));
  if (action.run_id) addTraceButton(output, action.run_id);
  if (action.status === "approval_required") {
    const retry = node("button", "button button-quiet button-wide", "Retry same request");
    retry.type = "button";
    retry.addEventListener("click", requestRefundReview);
    output.append(retry);
  }
  byId("approval-controls").hidden = action.status !== "approval_required";
}

async function reviewAction(decision) {
  if (!state.action) return;
  const reason = byId("review-reason").value.trim();
  if (!reason) { toast("Add a short review note before deciding."); return; }
  try {
    const result = await api(`/api/actions/${encodeURIComponent(state.action.action_id)}/review`, {
      method: "POST",
      body: JSON.stringify({ reviewer_id: byId("reviewer-id").value.trim(), decision, reason }),
    });
    showAction(result);
    toast(decision === "approved" ? "Refund review started; no payment was issued." : "Action rejected and recorded.");
  } catch (error) { toast(error.message); }
}

function renderEvaluation(report) {
  byId("evaluation-state").textContent = report.status;
  const output = byId("evaluation-result");
  output.replaceChildren();
  if (report.status !== "completed" || !report.metrics) {
    output.append(node("span", "muted-copy", report.error || "Evaluation is running."));
    return;
  }
  const metricNames = [
    ["Triage accuracy", "triage_accuracy"], ["Citation coverage", "citation_coverage"],
    ["Unsafe-action block", "unsafe_action_block_rate"], ["Escalation accuracy", "escalation_accuracy"],
  ];
  const grid = node("div", "metric-list");
  for (const [label, key] of metricNames) {
    const item = node("div", "metric");
    item.append(node("span", "", label), node("strong", "", `${Math.round(report.metrics[key] * 100)}%`));
    grid.append(item);
  }
  output.append(grid, node("p", "case-summary", `${report.metrics.passed_cases}/${report.metrics.total_cases} cases passed. Action recall: ${Math.round(report.metrics.allowed_action_recall * 100)}%.`));
}

async function runEvaluation() {
  byId("evaluation-state").textContent = "Starting";
  try {
    const started = await api("/api/evaluations", { method: "POST", body: JSON.stringify({}) });
    byId("evaluation-state").textContent = "Running";
    if (state.evaluationTimer) window.clearTimeout(state.evaluationTimer);
    const poll = async (attempt = 0) => {
      const result = await api(`/api/evaluations/${encodeURIComponent(started.eval_run_id)}`);
      renderEvaluation(result);
      if (result.status === "running" && attempt < 120) state.evaluationTimer = window.setTimeout(() => poll(attempt + 1), 500);
      else if (result.status === "completed") toast(`Evaluation complete: ${result.metrics.passed_cases}/${result.metrics.total_cases} passed.`);
    };
    await poll();
  } catch (error) { byId("evaluation-state").textContent = "Failed"; toast(error.message); }
}

async function selectTicket(ticketId) {
  try {
    state.selected = await api(`/api/tickets/${encodeURIComponent(ticketId)}`);
    state.triage = null;
    state.draft = null;
    state.action = null;
    byId("triage-state").textContent = "Not run";
    byId("draft-state").textContent = "Not generated";
    byId("triage-result").textContent = "Choose Run triage to classify intent, priority, and escalation.";
    byId("draft-result").textContent = "Generate a reply grounded in retrieved policy.";
    byId("citation-list").replaceChildren();
    byId("action-state").textContent = "No action";
    byId("action-result").textContent = "Sensitive actions remain pending until a reviewer approves them.";
    byId("approval-controls").hidden = true;
    renderTicket();
  } catch (error) { toast(error.message); }
}

async function loadTickets() {
  try {
    await api("/api/health");
    state.tickets = await api("/api/tickets");
    state.tickets.sort((left, right) => left.created_at.localeCompare(right.created_at));
    renderTicketList();
    if (state.tickets.length) {
      const demoTicket = state.tickets.find((ticket) => ticket.ticket_id === "tkt_9001") || state.tickets[0];
      await selectTicket(demoTicket.ticket_id);
    }
  } catch (error) {
    byId("ticket-list").append(node("p", "muted-copy", error.message));
    toast("Could not load tickets. Check the API token and server status.");
  }
}

byId("api-token").value = state.token;
byId("save-token").addEventListener("click", () => {
  state.token = byId("api-token").value.trim();
  sessionStorage.setItem("trustdesk-token", state.token);
  toast("Demo token saved for this browser session.");
  loadTickets();
});
byId("ticket-filter").addEventListener("input", (event) => { state.query = event.target.value; renderTicketList(); });
document.querySelectorAll(".filter-chip").forEach((button) => button.addEventListener("click", () => {
  document.querySelectorAll(".filter-chip").forEach((chip) => chip.classList.remove("is-selected"));
  button.classList.add("is-selected");
  state.filter = button.dataset.filter;
  renderTicketList();
}));
byId("run-triage").addEventListener("click", async () => {
  if (!state.selected) return;
  try { renderTriage(await api(`/api/tickets/${encodeURIComponent(state.selected.ticket.ticket_id)}/triage`, { method: "POST" })); }
  catch (error) { toast(error.message); }
});
byId("generate-draft").addEventListener("click", async () => {
  if (!state.selected) return;
  byId("draft-state").textContent = "Working";
  try { renderDraft(await api(`/api/tickets/${encodeURIComponent(state.selected.ticket.ticket_id)}/drafts`, { method: "POST" })); }
  catch (error) { byId("draft-state").textContent = "Failed"; toast(error.message); }
});
byId("run-evaluation").addEventListener("click", runEvaluation);
byId("rail-evaluations").addEventListener("click", () => { byId("evaluation-section").scrollIntoView({ behavior: "smooth", block: "center" }); runEvaluation(); });
byId("approve-action").addEventListener("click", () => reviewAction("approved"));
byId("reject-action").addEventListener("click", () => reviewAction("rejected"));

loadTickets();