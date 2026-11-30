const claimsListEl = document.getElementById("claimsList");
const packetDialog = document.getElementById("packetDialog");
const packetMarkdownEl = document.getElementById("packetMarkdown");
document.getElementById("closePacket").addEventListener("click", () => packetDialog.close());

const DEFAULT_API_ORIGIN = "http://127.0.0.1:4177";
const API_ORIGIN = window.location.protocol === "file:" ? DEFAULT_API_ORIGIN : window.location.origin;
if (window.location.protocol === "file:") window.location.replace(`${API_ORIGIN}/dashboard.html`);

const routeLabels = {
  emergency_escalation: ["Escalate to human", "danger"],
  policy_review: ["Policy review", "warning"],
  needs_docs: ["Needs docs", "warning"],
  special_investigation: ["SIU review", "neutral"],
  ready_for_adjuster: ["Ready for adjuster", ""],
};

const severityTone = {
  urgent: "danger",
  high: "warning",
  medium: "neutral",
  low: "",
};

const claimTypeLabel = {
  home_water_damage: "Home water damage",
  auto_collision: "Auto collision",
  theft_property_loss: "Theft / property loss",
  health_medical_reimbursement: "Medical reimbursement",
  travel_delay_cancellation: "Travel delay / cancellation",
  other: "Other",
};

function escapeHtml(value) {
  return String(value ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#039;");
}

function isBlank(value) {
  return !value || /^(not specified|unknown|none|n\/a)$/i.test(String(value).trim());
}

function formatDate(isoString) {
  if (!isoString) return "—";
  try {
    return new Date(isoString).toLocaleString([], {
      month: "short", day: "numeric", year: "numeric",
      hour: "2-digit", minute: "2-digit",
    });
  } catch {
    return isoString;
  }
}

function metaItem(label, value) {
  if (isBlank(value)) return "";
  return `
    <div class="claim-meta-item">
      <span class="meta-label">${escapeHtml(label)}</span>
      <span class="meta-value">${escapeHtml(value)}</span>
    </div>`;
}

function renderCard(claim) {
  const name = isBlank(claim.policyholder_name) ? null : claim.policyholder_name;
  const [routeText, routeTone] = routeLabels[claim.final_routing_decision] || [claim.final_routing_decision || "—", "neutral"];
  const sevTone = severityTone[claim.severity] || "neutral";
  const typeLabel = claimTypeLabel[claim.claim_type] || (claim.claim_type ? claim.claim_type.replace(/_/g, " ") : null);
  const desc = isBlank(claim.loss_description) ? "" : claim.loss_description;
  const amount = claim.estimated_loss_usd != null
    ? `$${Number(claim.estimated_loss_usd).toLocaleString(undefined, { minimumFractionDigits: 0, maximumFractionDigits: 2 })}`
    : null;

  return `
    <div class="card claim-card">
      <div class="card-head">
        <span class="card-kicker">Claim</span>
        <div style="display:flex;gap:8px;flex-wrap:wrap">
          ${claim.severity ? `<span class="pill ${sevTone}">${escapeHtml(claim.severity)}</span>` : ""}
          ${claim.final_routing_decision ? `<span class="pill ${routeTone}">${escapeHtml(routeText)}</span>` : ""}
        </div>
      </div>
      <div class="claim-name ${name ? "" : "unspecified"}">${escapeHtml(name || "Name not collected")}</div>
      <div class="claim-meta">
        ${metaItem("Policy", claim.policy_number)}
        ${metaItem("Claim type", typeLabel)}
        ${metaItem("Date of loss", claim.date_of_loss)}
        ${metaItem("Location", claim.loss_location)}
        ${amount ? metaItem("Est. loss", amount) : ""}
        ${metaItem("Intake status", claim.intake_status)}
      </div>
      ${desc ? `<p class="claim-desc">${escapeHtml(desc)}</p>` : ""}
      <div class="claim-footer">
        <span class="claim-timestamp">Submitted ${escapeHtml(formatDate(claim.created_at))}</span>
        <div class="claim-actions">
          <button class="ghost-button" type="button" data-session="${escapeHtml(claim.session_id)}">View packet</button>
        </div>
      </div>
    </div>`;
}

async function openPacket(sessionId) {
  packetMarkdownEl.textContent = "Loading…";
  packetDialog.showModal();
  try {
    const response = await fetch(`${API_ORIGIN}/api/claims/${encodeURIComponent(sessionId)}/packet`);
    const payload = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(payload.detail || `Status ${response.status}`);
    packetMarkdownEl.textContent = payload.markdown || "(No packet content)";
  } catch (error) {
    packetMarkdownEl.textContent = `Could not load packet: ${error.message}`;
  }
}

claimsListEl.addEventListener("click", (event) => {
  const button = event.target.closest("[data-session]");
  if (button) openPacket(button.dataset.session);
});

async function loadClaims() {
  claimsListEl.innerHTML = '<p class="claims-empty">Loading claims…</p>';
  try {
    const response = await fetch(`${API_ORIGIN}/api/claims`);
    const payload = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(payload.detail || `Status ${response.status}`);

    if (!payload.db_configured) {
      claimsListEl.innerHTML = `
        <div class="claims-notice">
          Database is not configured. Set <code>DATABASE_URL</code> in your <code>.env</code> file to persist and browse claims.
        </div>
        <p class="claims-empty">No claims to show — persistence is disabled.</p>`;
      return;
    }

    const claims = payload.claims || [];
    if (!claims.length) {
      claimsListEl.innerHTML = '<p class="claims-empty">No submitted claims yet. Complete an intake and click "New intake" to save it here.</p>';
      return;
    }

    claimsListEl.innerHTML = claims.map(renderCard).join("");
  } catch (error) {
    claimsListEl.innerHTML = `<p class="claims-empty">Could not load claims: ${escapeHtml(error.message)}</p>`;
  }
}

loadClaims();
