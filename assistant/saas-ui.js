(() => {
  "use strict";

  const $ = (selector, root = document) => root.querySelector(selector);
  const $$ = (selector, root = document) => [...root.querySelectorAll(selector)];
  const app = $("#application");
  const authGate = $("#auth-gate");
  const publicLanding = $("#public-landing");
  const toast = $("#notice");
  const pageTitles = { chat: "AI Chat", dashboard: "Dashboard", assistants: "My AI Assistants", reminders: "Reminders", usage: "Usage & costs", billing: "Plans & billing", keys: "API key", settings: "Settings", admin: "Admin" };
  let user = null;
  let plan = null;
  let conversations = [];
  let assistants = [];
  let models = [];
  let activePage = "chat";
  let activeAssistant = null;
  let authMode = "login";
  let assistantDocuments = [];
  let toastTimer = null;
  let byokConnected = false;
  let pendingDocuments = [];
  let deepThink = false;
  let publicPlansLoaded = false;

  function showToast(message, kind = "") {
    toast.textContent = message;
    toast.className = "toast" + (kind ? " " + kind : "") + " shown";
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => toast.classList.remove("shown"), 3500);
  }

  async function api(path, options = {}) {
    const headers = new Headers(options.headers || {});
    if (options.body && !headers.has("Content-Type")) headers.set("Content-Type", "application/json");
    const response = await fetch(path, { credentials: "same-origin", ...options, headers });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(data.error || "Request poora nahi hua. Dobara try karein.");
    return data;
  }

  function formatRupees(paise) {
    const value = Number(paise || 0) / 100;
    return value === 0 ? "Free" : "₹" + new Intl.NumberFormat("en-IN", { maximumFractionDigits: 0 }).format(value);
  }

  function formatNumber(value) { return new Intl.NumberFormat("en-IN", { maximumFractionDigits: 1 }).format(Number(value || 0)); }
  function formatUsd(value) { return "$" + Number(value || 0).toFixed(4); }
  function safeDate(value) {
    if (!value) return "—";
    const date = new Date(value.includes("T") ? value : value.replace(" ", "T") + "Z");
    return Number.isNaN(date.getTime()) ? value : date.toLocaleDateString("en-IN", { day: "numeric", month: "short" });
  }
  function escapeHtml(value) {
    return String(value ?? "").replace(/[&<>"']/g, (character) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[character]);
  }
  function emptyState(text) { return `<p class="muted mini">${escapeHtml(text)}</p>`; }

  function setAuthMode(mode) {
    authMode = mode;
    $("#auth-title").textContent = mode === "login" ? "Welcome back" : "Create your account";
    $("#auth-description").textContent = mode === "login" ? "Sign in to access your unified AI workspace." : "Aapki chats aur assistants is account mein private rahenge.";
    $("#auth-submit").innerHTML = mode === "login" ? 'Sign in <span>→</span>' : 'Create account <span>→</span>';
    $("#auth-switch-copy").textContent = mode === "login" ? "Naya account hai?" : "Pehle se account hai?";
    $("#auth-switch").textContent = mode === "login" ? "Sign up" : "Sign in";
    $("#auth-password").autocomplete = mode === "login" ? "current-password" : "new-password";
    $("#auth-error").textContent = "";
  }

  function showPublicLanding() {
    app.classList.add("hidden");
    authGate.classList.add("hidden");
    publicLanding.classList.remove("hidden");
    if (!publicPlansLoaded) loadPublicPlans();
  }

  function openAuth(mode = "register") {
    setAuthMode(mode);
    publicLanding.classList.add("hidden");
    authGate.classList.remove("hidden");
    setTimeout(() => $("#auth-email").focus(), 0);
  }

  function closeAuth() {
    authGate.classList.add("hidden");
    if (!user) publicLanding.classList.remove("hidden");
  }

  window.mitraOpenAuth = openAuth;
  window.mitraIsAuthenticated = () => Boolean(user);

  async function loadPublicPlans() {
    const host = $("#public-plan-list");
    try {
      const data = await api("/api/plans");
      const plans = data.plans || [];
      if (!plans.length) {
        host.innerHTML = '<p class="public-plans-loading">Plans abhi load nahi ho paaye.</p>';
        return;
      }
      host.replaceChildren();
      for (const item of plans) {
        const card = document.createElement("article");
        card.className = "public-plan-card" + (["pro", "business"].includes(item.id) ? " featured" : "");
        const price = item.id === "enterprise" ? "Custom" : formatRupees(item.price_paise);
        const limit = Number(item.monthly_message_limit || 0);
        const detail = limit ? `${formatNumber(limit)} AI messages / month` : item.id === "enterprise" ? "Custom usage limits" : "AI chat included";
        card.innerHTML = `<h3>${escapeHtml(item.name)}</h3><p class="public-plan-price">${escapeHtml(price)} <small>${item.price_paise ? "/ month" : ""}</small></p><p class="public-plan-detail">${escapeHtml(detail)}</p><button class="${item.id === "free" ? "secondary-button" : "primary-button"}" type="button">${item.id === "free" ? "Create free account" : "Get started"}</button>`;
        card.querySelector("button").addEventListener("click", () => openAuth("register"));
        host.append(card);
      }
      publicPlansLoaded = true;
    } catch {
      host.innerHTML = '<p class="public-plans-loading">Plans dekhne ke liye Mitra server chalu hona chahiye.</p>';
    }
  }

  function showAuthenticated(data) {
    user = data.user;
    plan = data.plan || { id: "free", name: "Free", monthly_message_limit: 100, feature_flags: {} };
    publicLanding.classList.add("hidden");
    app.classList.remove("hidden");
    authGate.classList.add("hidden");
    $("#user-email").textContent = user.email;
    $("#user-avatar").textContent = (user.email || "M").slice(0, 1).toUpperCase();
    $("#user-plan").textContent = `${plan.name || "Free"} plan`;
    $("#header-plan").innerHTML = `<i></i> ${escapeHtml(plan.name || "Free")} plan`;
    $("#connect-label").textContent = data.byokConnected ? "API key connected" : "Connect API key";
    $("#welcome-name").textContent = (user.email || "aap").split("@")[0];
    $("#settings-email").textContent = user.email;
    $$(".admin-nav").forEach((item) => item.classList.toggle("hidden", user.role !== "admin"));
    loadWorkspace().catch((error) => showToast(error.message, "error"));
  }

  async function checkSession() {
    try {
      const data = await api("/api/auth/session");
      if (data.authenticated) showAuthenticated(data);
      else showPublicLanding();
    } catch {
      showPublicLanding();
    }
  }

  $("#public-login").addEventListener("click", () => openAuth("login"));
  $("#public-signup").addEventListener("click", () => openAuth("register"));
  $("#public-chat").addEventListener("click", () => openAuth("register"));
  $("#preview-chat").addEventListener("click", () => openAuth("register"));
  $("#public-footer-chat").addEventListener("click", () => openAuth("register"));
  $("#auth-close").addEventListener("click", closeAuth);
  authGate.addEventListener("click", (event) => { if (event.target === authGate) closeAuth(); });
  $("#auth-switch").addEventListener("click", () => setAuthMode(authMode === "login" ? "register" : "login"));
  $("#auth-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    const button = $("#auth-submit");
    button.disabled = true;
    $("#auth-error").textContent = "";
    try {
      const data = await api(`/api/auth/${authMode}`, { method: "POST", body: JSON.stringify({ email: $("#auth-email").value.trim(), password: $("#auth-password").value }) });
      $("#auth-password").value = "";
      showAuthenticated(data);
      showToast(authMode === "login" ? "Welcome back!" : "Account ban gaya.");
    } catch (error) {
      $("#auth-error").textContent = error.message;
    } finally { button.disabled = false; }
  });

  async function loadWorkspace() {
    await Promise.all([loadModels(), loadConversations(), loadAssistants(), loadBillingOverview()]);
    renderHistory();
    await loadPage(activePage);
  }

  async function loadModels() {
    const data = await api("/api/models");
    models = data.models || [];
    const fills = [$("#model-select"), $("#assistant-model")];
    for (const select of fills) {
      const previous = select.value;
      select.replaceChildren();
      for (const model of models) {
        const option = document.createElement("option");
        option.value = model.id;
        option.textContent = model.display_name || model.id;
        option.disabled = model.available === false;
        select.append(option);
      }
      if (models.some((item) => item.id === previous)) select.value = previous;
    }
  }

  window.mitraSelectedModel = () => $("#model-select")?.value || models[0]?.id || "gpt-4o-mini";
  window.mitraChatOptions = () => ({
    assistant_id: $("#assistant-select")?.value || undefined,
    document_ids: pendingDocuments.filter((item) => !item.mime_type.startsWith("image/")).map((item) => item.id),
    image_ids: pendingDocuments.filter((item) => item.mime_type.startsWith("image/")).map((item) => item.id),
    deep_think: deepThink,
  });
  window.mitraEditMessage = async (conversationId, messageId, currentText) => {
    if (!conversationId || !messageId) return showToast("Is message ka saved record nahi mila.", "error");
    const content = prompt("Message edit karein; uske baad Mitra naya jawab banayega.", currentText);
    if (!content?.trim() || content.trim() === currentText) return;
    try {
      await api(`/api/conversations/${conversationId}/messages/${messageId}`, { method: "PATCH", body: JSON.stringify({ content: content.trim() }) });
      const conversation = await api(`/api/conversations/${conversationId}`);
      window.mitraLoadConversation(conversation.conversation, conversation.messages);
      showToast("Message edit ho gaya. Naya jawab ban raha hai.");
      window.mitraRegenerateLast?.();
    } catch (error) { showToast(error.message, "error"); }
  };

  async function loadConversations() {
    const data = await api("/api/conversations");
    conversations = data.conversations || [];
    renderHistory();
  }

  function renderHistory() {
    const query = $("#history-search").value.trim().toLowerCase();
    const shown = conversations.filter((item) => item.title.toLowerCase().includes(query));
    const host = $("#conversation-list");
    if (!shown.length) { host.innerHTML = emptyState(query ? "Is search se koi chat nahi mili." : "Abhi saved chat nahi hai."); return; }
    host.replaceChildren();
    for (const item of shown) {
      const row = document.createElement("div");
      row.className = "conversation-row";
      row.dataset.id = item.id;
      const open = document.createElement("button");
      open.className = "conversation-open";
      open.textContent = item.title;
      open.title = item.title;
      open.addEventListener("click", () => openConversation(item.id));
      const menu = document.createElement("button");
      menu.className = "conversation-menu";
      menu.textContent = "···";
      menu.title = "Rename ya delete";
      menu.addEventListener("click", async (event) => {
        event.stopPropagation();
        const action = prompt("‘r’ rename karein, ‘d’ delete karein", "r");
        if (action?.toLowerCase() === "r") {
          const title = prompt("Chat ka naya naam", item.title);
          if (title?.trim()) { try { await api(`/api/conversations/${item.id}`, { method: "PATCH", body: JSON.stringify({ title: title.trim() }) }); await loadConversations(); } catch (error) { showToast(error.message, "error"); } }
        } else if (action?.toLowerCase() === "d" && confirm("Ye chat delete karein?")) {
          try { await api(`/api/conversations/${item.id}`, { method: "DELETE" }); if (row.classList.contains("selected")) window.mitraNewChat(); await loadConversations(); showToast("Chat delete ho gayi."); } catch (error) { showToast(error.message, "error"); }
        }
      });
      row.append(open, menu);
      host.append(row);
    }
  }

  $("#history-search").addEventListener("input", renderHistory);
  $("#refresh-chats").addEventListener("click", () => loadConversations().catch((error) => showToast(error.message, "error")));
  $("#new-chat").addEventListener("click", () => { navigate("chat"); window.mitraNewChat(); $("#chat-input").focus(); });
  $("#clear-chat").addEventListener("click", () => { pendingDocuments = []; renderPendingFiles(); });
  $("#chat-form").addEventListener("submit", () => setTimeout(loadConversations, 1200));
  window.addEventListener("mitra:conversation-updated", (event) => {
    if (event.detail?.id) loadConversations().then(() => $$(".conversation-row").forEach((row) => row.classList.toggle("selected", row.dataset.id === event.detail.id))).catch(() => {});
  });
  window.addEventListener("mitra:new-chat", () => { $$(".conversation-row").forEach((row) => row.classList.remove("selected")); });

  async function openConversation(id) {
    try {
      const data = await api(`/api/conversations/${id}`);
      navigate("chat");
      window.mitraLoadConversation(data.conversation, data.messages);
      $$(".conversation-row").forEach((row) => row.classList.toggle("selected", row.dataset.id === id));
      $("#assistant-select").value = data.conversation.assistant_id || "";
      $("#model-select").value = data.conversation.model;
    } catch (error) { showToast(error.message, "error"); }
  }

  function navigate(page) {
    if (!pageTitles[page] || (page === "admin" && user?.role !== "admin")) page = "chat";
    activePage = page;
    $("#page-title").textContent = pageTitles[page];
    $$(".page").forEach((section) => section.classList.toggle("active-page", section.id === `page-${page}`));
    $$("[data-page]").forEach((button) => button.classList.toggle("active", button.dataset.page === page && button.classList.contains("nav-item")));
    document.body.classList.remove("menu-open");
    loadPage(page).catch((error) => showToast(error.message, "error"));
  }

  $$('[data-page]').forEach((button) => button.addEventListener("click", () => navigate(button.dataset.page)));
  $("#mobile-menu").addEventListener("click", () => document.body.classList.toggle("menu-open"));
  document.addEventListener("keydown", (event) => {
    if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "k") { event.preventDefault(); $("#new-chat").click(); }
    if (event.key === "Escape") { document.body.classList.remove("menu-open"); if (!authGate.classList.contains("hidden")) closeAuth(); }
  });

  async function loadPage(page) {
    if (page === "dashboard") return loadDashboard();
    if (page === "assistants") return loadAssistants();
    if (page === "usage") return loadUsage();
    if (page === "billing") return loadBilling();
    if (page === "keys") return loadKeys();
    if (page === "settings") return syncSettings();
    if (page === "admin" && user.role === "admin") return loadAdmin();
  }

  function metric(label, value, note, icon) {
    return `<article class="metric-card"><span class="metric-label">${escapeHtml(label)}</span><div class="metric-value">${escapeHtml(value)}</div><span class="metric-note">${escapeHtml(note || "")} ${icon ? `· ${escapeHtml(icon)}` : ""}</span></article>`;
  }

  async function loadDashboard() {
    const [usageData, billingData, assistantData] = await Promise.all([api("/api/usage"), api("/api/billing/overview"), api("/api/assistants")]);
    plan = billingData.plan;
    const usage = usageData.usage || {};
    $("#dashboard-cards").innerHTML = [
      metric("MESSAGES THIS MONTH", formatNumber(usage.messages), `${usageData.remaining_messages ?? "Unlimited"} remaining`, "✦"),
      metric("TOKENS USED", formatNumber(usage.total_tokens), "Input + output tokens", "⌁"),
      metric("ESTIMATED AI COST", formatUsd(usage.estimated_cost_usd), "Platform + BYOK estimate", "◌"),
      metric("CURRENT PLAN", billingData.plan.name, `${formatRupees(billingData.plan.price_paise)} / month`, "◇"),
    ].join("");
    const recent = conversations.slice(0, 5);
    $("#dashboard-recent-chats").innerHTML = recent.length ? recent.map((item) => `<button class="simple-row" data-open-chat="${escapeHtml(item.id)}"><span class="list-symbol">✦</span><span class="simple-row-main"><b>${escapeHtml(item.title)}</b><small>${formatNumber(item.message_count)} messages · ${safeDate(item.updated_at)}</small></span><span>→</span></button>`).join("") : emptyState("Nayi chat shuru karein; recent chats yahan dikhenge.");
    $$('[data-open-chat]').forEach((button) => button.addEventListener("click", () => openConversation(button.dataset.openChat)));
    const list = assistantData.assistants || [];
    $("#dashboard-assistants").innerHTML = list.length ? list.slice(0, 5).map((item) => `<button class="simple-row" data-edit-assistant="${escapeHtml(item.id)}"><span class="list-symbol">${escapeHtml(item.avatar || "✦")}</span><span class="simple-row-main"><b>${escapeHtml(item.name)}</b><small>${escapeHtml(item.description || "Custom AI assistant")}</small></span><span>→</span></button>`).join("") : emptyState("Apna pehla custom assistant banane ke liye Creator plan dekhein.");
    $$('[data-edit-assistant]').forEach((button) => button.addEventListener("click", () => openAssistant(button.dataset.editAssistant)));
  }

  async function loadAssistants() {
    const data = await api("/api/assistants");
    assistants = data.assistants || [];
    const host = $("#assistant-list");
    const select = $("#assistant-select");
    const selected = select.value;
    select.replaceChildren(new Option("Mitra", ""));
    assistants.forEach((assistant) => select.append(new Option(assistant.name, assistant.id)));
    if (assistants.some((item) => item.id === selected)) select.value = selected;
    const selectedAssistant = assistants.find((item) => item.id === select.value);
    if (selectedAssistant && models.some((item) => item.id === selectedAssistant.model && item.available !== false)) {
      $("#model-select").value = selectedAssistant.model;
    }
    host.innerHTML = assistants.length ? assistants.map((item) => `<article class="assistant-card"><span class="icon-avatar">${escapeHtml(item.avatar || "✦")}</span><h2>${escapeHtml(item.name)}</h2><p>${escapeHtml(item.description || "Custom AI assistant")} · ${item.document_count || 0} files</p><div class="assistant-card-actions"><button class="secondary-button" data-edit-assistant="${escapeHtml(item.id)}">Edit</button><button class="text-button" data-test-assistant="${escapeHtml(item.id)}">Test chat</button><button class="text-button" data-delete-assistant="${escapeHtml(item.id)}">Delete</button></div></article>`).join("") : `<article class="surface-card empty"><span>◈</span><b>No custom assistants yet</b><small>${plan.feature_flags?.builder ? "Create a helper with its own instructions and files." : "Custom assistants are included in Creator and higher plans."}</small>${plan.feature_flags?.builder ? "" : '<button class="secondary-button" data-page="billing">View plans</button>'}</article>`;
    $$('[data-edit-assistant]').forEach((button) => button.addEventListener("click", () => openAssistant(button.dataset.editAssistant)));
    $$('[data-test-assistant]').forEach((button) => button.addEventListener("click", () => { select.value = button.dataset.testAssistant; const item = assistants.find((assistant) => assistant.id === select.value); if (item && models.some((model) => model.id === item.model && model.available !== false)) $("#model-select").value = item.model; window.mitraNewChat(); navigate("chat"); $("#chat-input").focus(); }));
    $$('[data-delete-assistant]').forEach((button) => button.addEventListener("click", async () => {
      if (!confirm("Is assistant aur uski files delete karein?")) return;
      try { await api(`/api/assistants/${button.dataset.deleteAssistant}`, { method: "DELETE" }); await loadAssistants(); showToast("Assistant delete ho gaya."); }
      catch (error) { showToast(error.message, "error"); }
    }));
  }

  $("#assistant-select").addEventListener("change", () => {
    const selectedAssistant = assistants.find((item) => item.id === $("#assistant-select").value);
    if (selectedAssistant && models.some((item) => item.id === selectedAssistant.model && item.available !== false)) {
      $("#model-select").value = selectedAssistant.model;
    }
    window.mitraNewChat();
    $$(".conversation-row").forEach((row) => row.classList.remove("selected"));
    pendingDocuments = [];
    renderPendingFiles();
  });

  function openAssistantEditor() {
    $("#assistant-editor").classList.remove("hidden");
    $("#assistant-editor").scrollIntoView({ behavior: "smooth", block: "start" });
  }
  function clearAssistantEditor() {
    activeAssistant = null; assistantDocuments = [];
    $("#assistant-form").reset(); $("#assistant-id").value = ""; $("#assistant-temperature").value = "0.7"; $("#temperature-label").textContent = "0.7";
    $("#assistant-editor-title").textContent = "Naya assistant";
    $("#assistant-documents").classList.add("hidden"); $("#assistant-publish").classList.add("hidden");
    $("#assistant-editor").classList.remove("hidden");
  }
  $("#assistant-new").addEventListener("click", clearAssistantEditor);
  $("#assistant-editor-close").addEventListener("click", () => $("#assistant-editor").classList.add("hidden"));
  $("#assistant-temperature").addEventListener("input", (event) => $("#temperature-label").textContent = Number(event.target.value).toFixed(1));

  async function openAssistant(id) {
    try {
      const data = await api(`/api/assistants/${id}`);
      const item = data.assistant;
      activeAssistant = item; assistantDocuments = data.documents || [];
      $("#assistant-id").value = item.id; $("#assistant-name").value = item.name; $("#assistant-description").value = item.description;
      $("#assistant-instructions").value = item.instructions; $("#assistant-model").value = item.model;
      $("#assistant-temperature").value = item.temperature; $("#temperature-label").textContent = Number(item.temperature).toFixed(1);
      $("#assistant-welcome").value = item.welcome_message; $("#assistant-origins").value = (item.allowed_origins || []).join(", ");
      $("#assistant-editor-title").textContent = `Edit ${item.name}`;
      $("#assistant-documents").classList.remove("hidden"); $("#assistant-publish").classList.remove("hidden");
      $("#publish-assistant").classList.toggle("hidden", item.published); $("#unpublish-assistant").classList.toggle("hidden", !item.published);
      $("#embed-code").value = item.embed_code || "";
      renderAssistantFiles(); openAssistantEditor();
    } catch (error) { showToast(error.message, "error"); }
  }

  $("#assistant-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    const body = {
      name: $("#assistant-name").value.trim(), description: $("#assistant-description").value.trim(),
      model: $("#assistant-model").value, temperature: Number($("#assistant-temperature").value),
      instructions: $("#assistant-instructions").value, welcome_message: $("#assistant-welcome").value,
    };
    const id = $("#assistant-id").value;
    try {
      const data = await api(id ? `/api/assistants/${id}` : "/api/assistants", { method: id ? "PATCH" : "POST", body: JSON.stringify(body) });
      activeAssistant = data.assistant; $("#assistant-id").value = data.assistant.id;
      $("#assistant-editor-title").textContent = `Edit ${data.assistant.name}`;
      $("#assistant-documents").classList.remove("hidden"); $("#assistant-publish").classList.remove("hidden");
      $("#publish-assistant").classList.toggle("hidden", data.assistant.published); $("#unpublish-assistant").classList.toggle("hidden", !data.assistant.published);
      $("#embed-code").value = data.assistant.embed_code || "";
      await loadAssistants(); showToast("Assistant save ho gaya.");
    } catch (error) { showToast(error.message, "error"); }
  });

  $("#assistant-test").addEventListener("click", () => {
    if (!$("#assistant-id").value) { showToast("Pehle assistant save karein.", "error"); return; }
    $("#assistant-select").value = $("#assistant-id").value;
    window.mitraNewChat(); navigate("chat"); $("#chat-input").focus();
  });

  function renderAssistantFiles() {
    $("#assistant-file-list").innerHTML = assistantDocuments.length ? assistantDocuments.map((file) => `<div class="simple-row"><span class="list-symbol">▤</span><span class="simple-row-main"><b>${escapeHtml(file.filename)}</b><small>${formatNumber(file.byte_size)} bytes · ${safeDate(file.created_at)}</small></span><button class="text-button" data-delete-file="${escapeHtml(file.id)}">Remove</button></div>`).join("") : emptyState("Is assistant ke saath koi file share nahi hui.");
    $$('[data-delete-file]').forEach((button) => button.addEventListener("click", async () => {
      try { await api(`/api/files/${button.dataset.deleteFile}`, { method: "DELETE" }); assistantDocuments = assistantDocuments.filter((item) => item.id !== button.dataset.deleteFile); renderAssistantFiles(); }
      catch (error) { showToast(error.message, "error"); }
    }));
  }

  function readFileBase64(file) {
    return new Promise((resolve, reject) => {
      const reader = new FileReader();
      reader.onload = () => resolve(String(reader.result).split(",")[1] || "");
      reader.onerror = () => reject(new Error("File read nahi hui."));
      reader.readAsDataURL(file);
    });
  }

  async function uploadFile(file, assistantId = "", conversationId = "") {
    if (!file) return;
    if (file.size > 12 * 1024 * 1024) throw new Error("File 12 MB se chhoti honi chahiye.");
    const data = await api("/api/files", { method: "POST", body: JSON.stringify({ filename: file.name, mime_type: file.type || "application/octet-stream", data_base64: await readFileBase64(file), assistant_id: assistantId || undefined, conversation_id: conversationId || undefined }) });
    return data.document;
  }

  $("#assistant-file-input").addEventListener("change", async (event) => {
    const file = event.target.files[0]; event.target.value = "";
    if (!file || !activeAssistant) return;
    try {
      showToast("File upload ho rahi hai…");
      const added = await uploadFile(file, activeAssistant.id);
      assistantDocuments.unshift({ ...added, created_at: new Date().toISOString() });
      renderAssistantFiles(); await loadAssistants(); showToast("Knowledge file add ho gayi.");
    } catch (error) { showToast(error.message, "error"); }
  });

  function renderPendingFiles() {
    const host = $("#attachment-list"); host.replaceChildren();
    pendingDocuments.forEach((item) => {
      const chip = document.createElement("span"); chip.className = "file-chip"; chip.textContent = `✓ ${item.filename}`; chip.title = "Chat ke liye attached"; host.append(chip);
    });
  }
  $("#attach-button").addEventListener("click", () => $("#file-input").click());
  $("#file-input").addEventListener("change", async (event) => {
    const file = event.target.files[0]; event.target.value = "";
    if (!file) return;
    try {
      $("#upload-status").textContent = "File upload ho rahi hai…";
      const uploaded = await uploadFile(file, $("#assistant-select").value);
      pendingDocuments.push(uploaded); renderPendingFiles();
      $("#upload-status").textContent = uploaded.has_text ? "File ready hai. Agle message mein uske baare mein poochhein." : "Image ready hai. Agle message mein uske baare mein poochhein.";
    } catch (error) { $("#upload-status").textContent = error.message; showToast(error.message, "error"); }
  });
  $("#deep-think").addEventListener("click", (event) => {
    deepThink = !deepThink;
    event.currentTarget.classList.toggle("active", deepThink);
    event.currentTarget.innerHTML = deepThink ? "◉ <span>Deep Think on</span>" : "◉ <span>Deep Think</span>";
    showToast(deepThink ? "Deep Think prompt mode on." : "Deep Think mode off.");
  });
  $$(".suggestion[data-prompt]").forEach((button) => button.addEventListener("click", () => {
    navigate("chat"); $("#chat-input").value = button.dataset.prompt; $("#chat-input").focus();
  }));

  async function loadUsage() {
    const data = await api("/api/usage");
    const usage = data.usage || {};
    $("#usage-cards").innerHTML = [
      metric("MESSAGES", formatNumber(usage.messages), `${data.remaining_messages ?? "Unlimited"} remaining`, "✦"),
      metric("INPUT TOKENS", formatNumber(usage.input_tokens), "This billing month", "↘"),
      metric("OUTPUT TOKENS", formatNumber(usage.output_tokens), "This billing month", "↗"),
      metric("ESTIMATED AI COST", formatUsd(usage.estimated_cost_usd), "Provider cost estimate", "◌"),
    ].join("");
    const days = data.daily || [];
    const buckets = Array.from({ length: 30 }, (_, index) => {
      const day = new Date(); day.setDate(day.getDate() - (29 - index));
      const key = day.toISOString().slice(0, 10);
      return { key, value: Number(days.find((item) => item.day === key)?.messages || 0) };
    });
    const max = Math.max(1, ...buckets.map((item) => item.value));
    $("#usage-chart").innerHTML = buckets.map((item, index) => `<div class="usage-bar-wrap" title="${item.key}: ${item.value} messages"><div class="usage-bar" style="height:${Math.max(3, item.value / max * 100)}%"></div>${index % 5 === 0 ? `<small class="usage-day">${item.key.slice(8)}</small>` : ""}</div>`).join("");
    const modelsUsed = data.models || [];
    $("#usage-models").innerHTML = modelsUsed.length ? modelsUsed.map((item) => `<div class="simple-row"><span class="list-symbol">✦</span><span class="simple-row-main"><b>${escapeHtml(item.model)}</b><small>${formatNumber(item.messages)} messages · ${formatNumber(item.input_tokens + item.output_tokens)} tokens</small></span><span class="muted mini">${formatUsd(item.cost)}</span></div>`).join("") : emptyState("Abhi is month AI usage nahi hai.");
  }
  $("#usage-refresh").addEventListener("click", () => loadUsage().then(() => showToast("Usage refresh ho gayi." )).catch((error) => showToast(error.message, "error")));

  async function loadBillingOverview() {
    const data = await api("/api/billing/overview");
    plan = data.plan;
    $("#header-plan").innerHTML = `<i></i> ${escapeHtml(plan.name)} plan`;
    $("#user-plan").textContent = `${plan.name} plan`;
    $("#billing-current-plan").textContent = `${plan.name} · ${formatRupees(plan.price_paise)} / month`;
    return data;
  }

  async function loadBilling() {
    const [overview, plansData, invoicesData] = await Promise.all([api("/api/billing/overview"), api("/api/plans"), api("/api/billing/invoices")]);
    plan = overview.plan;
    $("#billing-current-plan").textContent = `${plan.name} · ${formatRupees(plan.price_paise)} / month`;
    const statusBox = $("#billing-status");
    statusBox.className = "inline-notice";
    statusBox.replaceChildren(document.createTextNode(overview.razorpay_configured ? "Razorpay connected hai. Access backend verification aur gateway webhooks ke baad update hota hai." : "Razorpay credentials abhi configure nahi hain. Plans dikh rahe hain, payment fake success nahi dikhayegi."));
    if (overview.subscription?.status) {
      const lifecycle = document.createElement("span");
      lifecycle.textContent = ` Current subscription: ${overview.subscription.status}${overview.subscription.current_end ? ` · period end ${safeDate(overview.subscription.current_end)}` : ""}.`;
      statusBox.append(lifecycle);
    }
    if (overview.can_cancel) {
      const cancel = document.createElement("button"); cancel.className = "secondary-button"; cancel.textContent = "Cancel at period end";
      cancel.addEventListener("click", async () => {
        if (!confirm("Subscription ko current billing period ke end par cancel karein?")) return;
        try { await api("/api/billing/cancel", { method: "POST", body: JSON.stringify({ cancel_at_cycle_end: true }) }); await loadBilling(); showToast("Subscription cancellation schedule ho gayi."); }
        catch (error) { showToast(error.message, "error"); }
      });
      statusBox.append(document.createElement("br"), cancel);
    }
    $("#plan-grid").innerHTML = (plansData.plans || []).map((item) => {
      const features = [`${formatNumber(item.monthly_message_limit)} messages / month`, `${formatNumber(item.assistant_limit)} custom assistants`, item.feature_flags?.uploads ? "Document and image uploads" : "No document uploads", item.feature_flags?.embed ? "Website chatbot embed" : "No website embed"];
      const current = item.id === overview.plan.id;
      const paid = Number(item.price_paise) > 0;
      return `<article class="plan-card ${item.id === "pro" ? "featured" : ""}"><span class="eyebrow">${escapeHtml(item.id.toUpperCase())}</span><h2>${escapeHtml(item.name)}</h2><div class="plan-price">${formatRupees(item.price_paise)}<small>${paid ? " / month" : item.id === "enterprise" ? " / custom" : " / forever"}</small></div><ul class="plan-features">${features.map((feature) => `<li>${escapeHtml(feature)}</li>`).join("")}</ul>${current ? '<button class="secondary-button" disabled>Current plan</button>' : paid ? `<button class="${overview.razorpay_configured ? "primary-button" : "secondary-button"}" data-subscribe="${escapeHtml(item.id)}" ${overview.razorpay_configured ? "" : "disabled"}>${overview.razorpay_configured ? "Choose plan" : "Razorpay not configured"}</button>` : `<button class="secondary-button" disabled>${item.id === "enterprise" ? "Contact sales" : "Included"}</button>`}</article>`;
    }).join("");
    $$('[data-subscribe]').forEach((button) => button.addEventListener("click", () => subscribe(button.dataset.subscribe)));
    const invoices = invoicesData.invoices || [];
    $("#invoice-list").innerHTML = invoices.length ? invoices.map((item) => `<div class="simple-row"><span class="list-symbol">▤</span><span class="simple-row-main"><b>${escapeHtml(item.invoice_number || item.razorpay_payment_id || "Payment")}</b><small>${escapeHtml(item.plan_name || "Subscription")} · ${safeDate(item.created_at)} · ${escapeHtml(item.status)}</small></span><span class="muted mini">${escapeHtml(formatRupees(item.amount_paise))}</span></div>`).join("") : emptyState("Verified payments yahan dikhenge.");
  }

  async function subscribe(planId) {
    try {
      if (!window.Razorpay) await new Promise((resolve, reject) => { const script = document.createElement("script"); script.src = "https://checkout.razorpay.com/v1/checkout.js"; script.onload = resolve; script.onerror = () => reject(new Error("Razorpay checkout load nahi hua.")); document.head.append(script); });
      const created = await api("/api/billing/subscribe", { method: "POST", body: JSON.stringify({ plan_id: planId }) });
      const checkout = new window.Razorpay({ key: created.key_id, subscription_id: created.subscription_id, name: "Mitra AI", description: `${created.plan_name} monthly plan`, theme: { color: "#d653a7" }, handler: async (result) => {
        try {
          await api("/api/billing/verify", { method: "POST", body: JSON.stringify({ razorpay_subscription_id: result.razorpay_subscription_id, razorpay_payment_id: result.razorpay_payment_id, razorpay_signature: result.razorpay_signature }) });
          await loadBilling(); showToast("Payment gateway ne subscription verify kar di.");
        } catch (error) { showToast(error.message, "error"); }
      } });
      checkout.on("payment.failed", () => showToast("Payment poori nahi hui. Billing page par status check karein.", "error"));
      checkout.open();
    } catch (error) { showToast(error.message, "error"); }
  }

  async function loadKeys() {
    const data = await api("/api/keys");
    byokConnected = Boolean(data.byok?.connected);
    $("#key-state").textContent = byokConnected ? `Connected · ••••${data.byok.fingerprint}` : "Not connected";
    $("#key-note").textContent = byokConnected ? `Verified key ending ${data.byok.fingerprint}, updated ${safeDate(data.byok.updated_at)}. The original secret is never shown again.` : "Key ko sirf HTTPS par submit karein. Production mein DATA_ENCRYPTION_KEY set hona zaroori hai.";
    $("#platform-key-state").textContent = data.platform_key_available ? "Platform AI key configured." : "Platform AI key configured nahi hai. Apni API key jodein.";
    $("#connect-label").textContent = byokConnected ? "API key connected" : "Connect API key";
  }
  $("#key-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    const button = $("#key-form button[type=submit]"); button.disabled = true;
    const key = $("#api-key-input").value;
    try {
      await api("/api/keys/openai", { method: "POST", body: JSON.stringify({ api_key: key }) });
      $("#api-key-input").value = ""; showToast("OpenAI key verify aur encrypt ho gayi."); await loadKeys();
    } catch (error) { showToast(error.message, "error"); }
    finally { button.disabled = false; }
  });
  $("#remove-key").addEventListener("click", async () => {
    try { await api("/api/keys/openai", { method: "DELETE" }); await loadKeys(); showToast("Saved BYOK key remove ho gayi."); }
    catch (error) { showToast(error.message, "error"); }
  });

  function syncSettings() {
    $("#settings-email").textContent = user.email;
    $("#settings-voice").checked = $("#speak-toggle").checked;
    $("#theme-select").value = localStorage.getItem("mitra-theme") || "light";
    document.body.classList.toggle("dark", $("#theme-select").value === "dark");
  }
  $("#settings-voice").addEventListener("change", (event) => { $("#speak-toggle").checked = event.target.checked; });
  $("#speak-toggle").addEventListener("change", (event) => { $("#settings-voice").checked = event.target.checked; });
  $("#theme-select").addEventListener("change", (event) => { localStorage.setItem("mitra-theme", event.target.value); document.body.classList.toggle("dark", event.target.value === "dark"); });
  $("#settings-open-pet").addEventListener("click", () => $("#pet-toggle").click());
  $("#logout-button").addEventListener("click", async () => {
    try { await api("/api/auth/logout", { method: "POST", body: "{}" }); location.reload(); }
    catch (error) { showToast(error.message, "error"); }
  });

  async function loadAdmin() {
    const data = await api("/api/admin/overview");
    $("#admin-cards").innerHTML = [
      metric("REGISTERED USERS", formatNumber(data.users), "Active accounts", "♙"),
      metric("PAID SUBSCRIPTIONS", formatNumber(data.active_subscriptions), "Active / authenticated", "◇"),
      metric("VERIFIED REVENUE", formatRupees(data.revenue_paise), "Captured and authorized", "₹"),
      metric("PLATFORM API COST", formatUsd(data.usage.api_cost), `${formatNumber(data.usage.messages)} messages · ${formatNumber(data.usage.input_tokens + data.usage.output_tokens)} tokens`, "⌁"),
      metric("REVENUE LESS AI COST", data.estimated_profit_paise === null ? "Set USD/INR" : formatRupees(data.estimated_profit_paise), data.usd_to_inr > 0 ? `₹${data.usd_to_inr}/USD · before other expenses` : "Set rate in controls", "≈"),
      metric("FAILED AI REQUESTS", formatNumber(data.failed_requests_30d), "Last 30 days", "!"),
    ].join("");
    await Promise.all([loadAdminUsers(), loadAdminPlans(), loadAdminModels(), loadAdminSettings(), loadAdminAnalytics(data)]);
  }
  let adminQueryTimer;
  $("#admin-user-search").addEventListener("input", () => { clearTimeout(adminQueryTimer); adminQueryTimer = setTimeout(loadAdminUsers, 250); });
  async function loadAdminUsers() {
    const [data, planData] = await Promise.all([
      api(`/api/admin/users?q=${encodeURIComponent($("#admin-user-search").value.trim())}`),
      api("/api/admin/plans"),
    ]);
    const activePlans = planData.plans || [];
    const host = $("#admin-users");
    host.innerHTML = `<table class="admin-table"><thead><tr><th>Email</th><th>Plan</th><th>Messages</th><th>Status / role</th></tr></thead><tbody>${(data.users || []).map((item) => `<tr><td>${escapeHtml(item.email)}</td><td><select data-plan-user="${escapeHtml(item.id)}">${activePlans.map((candidate) => `<option value="${escapeHtml(candidate.id)}" ${candidate.id === item.plan_id ? "selected" : ""}>${escapeHtml(candidate.name)}</option>`).join("")}</select></td><td>${formatNumber(item.messages)}</td><td><select data-user-id="${escapeHtml(item.id)}" data-old-status="${escapeHtml(item.status)}"><option value="${escapeHtml(item.status)}">${escapeHtml(item.status)}</option><option value="${item.status === "active" ? "blocked" : "active"}">${item.status === "active" ? "blocked" : "active"}</option></select> <select data-role-id="${escapeHtml(item.id)}"><option value="${escapeHtml(item.role)}">${escapeHtml(item.role)}</option><option value="${item.role === "admin" ? "user" : "admin"}">${item.role === "admin" ? "user" : "admin"}</option></select></td></tr>`).join("")}</tbody></table>`;
    $$('[data-user-id]').forEach((select) => select.addEventListener("change", async () => {
      try { await api(`/api/admin/users/${select.dataset.userId}`, { method: "PATCH", body: JSON.stringify({ status: select.value }) }); showToast("User status update ho gaya."); }
      catch (error) { select.value = select.dataset.oldStatus; showToast(error.message, "error"); }
    }));
    $$('[data-role-id]').forEach((select) => select.addEventListener("change", async () => {
      try { await api(`/api/admin/users/${select.dataset.roleId}`, { method: "PATCH", body: JSON.stringify({ role: select.value }) }); showToast("User role update ho gaya."); }
      catch (error) { showToast(error.message, "error"); }
    }));
    $$('[data-plan-user]').forEach((select) => select.addEventListener("change", async () => {
      const oldValue = select.querySelector("option[selected]")?.value;
      try { await api(`/api/admin/users/${select.dataset.planUser}`, { method: "PATCH", body: JSON.stringify({ plan_id: select.value }) }); showToast("User plan update ho gaya."); }
      catch (error) { if (oldValue) select.value = oldValue; showToast(error.message, "error"); }
    }));
  }
  async function loadAdminPlans() {
    const data = await api("/api/admin/plans");
    $("#admin-plans").innerHTML = (data.plans || []).map((item) => `<div class="simple-row"><span class="simple-row-main"><b>${escapeHtml(item.name)}</b><small>${formatRupees(item.price_paise)} · ${formatNumber(item.monthly_message_limit)} messages · ${formatNumber(item.assistant_limit)} assistants</small></span><button class="text-button" data-edit-plan="${escapeHtml(item.id)}">Edit</button></div>`).join("");
    $$('[data-edit-plan]').forEach((button) => button.addEventListener("click", async () => {
      const item = data.plans.find((candidate) => candidate.id === button.dataset.editPlan); if (!item) return;
      const price = prompt(`${item.name} monthly price in rupees`, String(item.price_paise / 100)); if (price === null) return;
      const messages = prompt("Messages per month", String(item.monthly_message_limit)); if (messages === null) return;
      const assistantsCount = prompt("Assistant limit", String(item.assistant_limit)); if (assistantsCount === null) return;
      try { await api(`/api/admin/plans/${item.id}`, { method: "PATCH", body: JSON.stringify({ price_paise: Math.round(Number(price) * 100), monthly_message_limit: Number(messages), assistant_limit: Number(assistantsCount) }) }); await loadAdminPlans(); showToast("Plan settings save ho gayi."); }
      catch (error) { showToast(error.message, "error"); }
    }));
  }
  async function loadAdminModels() {
    const data = await api("/api/admin/models");
    $("#admin-models").innerHTML = (data.models || []).map((item) => `<div class="simple-row"><span class="simple-row-main"><b>${escapeHtml(item.display_name)} ${item.is_active ? "" : "· off"}</b><small>${escapeHtml(item.id)} · input $${item.input_usd_per_million}/M · output $${item.output_usd_per_million}/M</small></span><button class="text-button" data-edit-model="${escapeHtml(item.id)}">Edit</button></div>`).join("");
    $$('[data-edit-model]').forEach((button) => button.addEventListener("click", async () => {
      const item = data.models.find((candidate) => candidate.id === button.dataset.editModel); if (!item) return;
      const input = prompt("Input USD per million tokens", item.input_usd_per_million); if (input === null) return;
      const output = prompt("Output USD per million tokens", item.output_usd_per_million); if (output === null) return;
      try { await api(`/api/admin/models/${item.id}`, { method: "PATCH", body: JSON.stringify({ input_usd_per_million: Number(input), output_usd_per_million: Number(output) }) }); await loadAdminModels(); showToast("Model rates update ho gaye."); }
      catch (error) { showToast(error.message, "error"); }
    }));
  }
  async function loadAdminSettings() {
    const data = await api("/api/admin/settings");
    $("#spending-limit").value = data.settings.platform_spending_limit_usd;
    $("#fx-rate").value = data.settings.usd_to_inr;
    $("#admin-integrations").textContent = `Platform OpenAI key: ${data.settings.platform_api_key_available ? "configured" : "missing"} · Razorpay: ${data.settings.razorpay_configured ? "configured" : "missing"}. Secrets sirf deployment environment mein set karein.`;
  }
  async function loadAdminAnalytics(data) {
    $("#admin-top-models").innerHTML = data.top_models.length ? data.top_models.map((item) => `<div class="simple-row"><span class="list-symbol">✦</span><span class="simple-row-main"><b>${escapeHtml(item.model)}</b><small>${formatNumber(item.requests)} requests · ${formatNumber(item.tokens)} tokens</small></span></div>`).join("") : emptyState("Abhi model usage nahi hai.");
    $("#admin-active-users").innerHTML = data.active_users.length ? data.active_users.map((item) => `<div class="simple-row"><span class="list-symbol">♙</span><span class="simple-row-main"><b>${escapeHtml(item.email)}</b><small>${formatNumber(item.messages)} messages</small></span></div>`).join("") : emptyState("Abhi active users nahi hain.");
    const paymentData = await api("/api/admin/payments");
    $("#admin-payments").innerHTML = paymentData.payments.length ? paymentData.payments.map((item) => `<div class="simple-row"><span class="list-symbol">₹</span><span class="simple-row-main"><b>${escapeHtml(item.email)} · ${escapeHtml(formatRupees(item.amount_paise))}</b><small>${escapeHtml(item.plan_name || "Subscription")} · ${escapeHtml(item.status)} · ${safeDate(item.created_at)}</small></span></div>`).join("") : emptyState("Payment transactions yahan dikhenge.");
  }
  $("#admin-settings-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    try { await api("/api/admin/settings", { method: "PATCH", body: JSON.stringify({ platform_spending_limit_usd: Number($("#spending-limit").value), usd_to_inr: Number($("#fx-rate").value) }) }); showToast("Platform controls save ho gaye."); }
    catch (error) { showToast(error.message, "error"); }
  });
  $("#admin-refresh").addEventListener("click", () => loadAdmin().then(() => showToast("Admin data refresh ho gaya.")).catch((error) => showToast(error.message, "error")));

  $("#assistant-origins").addEventListener("change", () => {});
  $("#publish-assistant").addEventListener("click", async () => {
    const id = $("#assistant-id").value; if (!id) { showToast("Pehle assistant save karein.", "error"); return; }
    const origins = $("#assistant-origins").value.split(",").map((item) => item.trim()).filter(Boolean);
    try {
      await api(`/api/assistants/${id}`, { method: "PATCH", body: JSON.stringify({ allowed_origins: origins }) });
      const data = await api(`/api/assistants/${id}/publish`, { method: "POST", body: "{}" });
      activeAssistant = data.assistant; $("#embed-code").value = data.assistant.embed_code;
      $("#publish-assistant").classList.add("hidden"); $("#unpublish-assistant").classList.remove("hidden");
      await loadAssistants(); showToast("Assistant publish ho gaya.");
    } catch (error) { showToast(error.message, "error"); }
  });
  $("#unpublish-assistant").addEventListener("click", async () => {
    const id = $("#assistant-id").value;
    try { const data = await api(`/api/assistants/${id}/unpublish`, { method: "POST", body: "{}" }); activeAssistant = data.assistant; $("#embed-code").value = ""; $("#publish-assistant").classList.remove("hidden"); $("#unpublish-assistant").classList.add("hidden"); await loadAssistants(); showToast("Assistant unpublish ho gaya."); }
    catch (error) { showToast(error.message, "error"); }
  });
  $("#copy-embed").addEventListener("click", async () => {
    if (!$("#embed-code").value) return showToast("Pehle assistant publish karein.", "error");
    try { await navigator.clipboard.writeText($("#embed-code").value); showToast("Embed code copy ho gaya."); }
    catch { $("#embed-code").select(); document.execCommand("copy"); showToast("Embed code copy ho gaya."); }
  });

  async function loadBillingForSidebar() { try { await loadBillingOverview(); } catch {} }
  $("#profile-menu").addEventListener("click", () => navigate("settings"));
  $("#alerts-button").addEventListener("click", enableNotifications);
  $("#alerts-button-secondary").addEventListener("click", enableNotifications);
  $("#alerts-button-reminders").addEventListener("click", enableNotifications);
  async function enableNotifications() {
    if (!("Notification" in window)) return showToast("Ye browser notifications support nahi karta.", "error");
    const permission = await Notification.requestPermission();
    showToast(permission === "granted" ? "Browser alerts on ho gaye." : "Browser alerts allow nahi hue.", permission === "granted" ? "" : "error");
  }

  $("#temperature-label").textContent = "0.7";
  const savedTheme = localStorage.getItem("mitra-theme");
  if (savedTheme) document.body.classList.toggle("dark", savedTheme === "dark");
  checkSession();
})();
