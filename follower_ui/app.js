"use strict";

const byId = (id) => document.getElementById(id);
const owner = byId("owner");
const home = byId("home");
const sectionPage = byId("section-page");
const backHome = byId("back-home");
const pageTitle = byId("page-title");
const accountCount = byId("account-count");
const search = byId("search");
const refresh = byId("refresh");
const review = byId("review");
const selectShown = byId("select-shown");
const selectionCount = byId("selection-count");
const clearSelection = byId("clear-selection");
const accountsList = byId("accounts");
const rowTemplate = byId("account-row");
const feedback = byId("feedback");
const operationProgress = byId("operation-progress");
const progressFill = byId("progress-fill");
const empty = byId("empty");
const confirmation = byId("confirmation");
const confirm = byId("confirm");

const sections = {
  unfollow: {
    title: "Doesn’t follow you back",
    label: "Unfollow",
    ongoing: "Unfollowing",
    completed: "Unfollowed",
    emptyMessage: "Everyone you follow also follows you back.",
    accounts: [],
    selected: new Set(),
    query: "",
  },
  follow: {
    title: "Followers you haven’t followed back",
    label: "Follow",
    ongoing: "Following",
    completed: "Followed",
    emptyMessage: "You’ve followed back everyone who follows you.",
    accounts: [],
    selected: new Set(),
    query: "",
  },
};

let activeAction = null;
let shown = [];
let loaded = false;
let busy = false;
let hideProgressTimer;

function amount(count, singular, plural = `${singular}s`) {
  return `${count} ${count === 1 ? singular : plural}`;
}

function showFeedback(message, error = false) {
  feedback.textContent = message;
  feedback.classList.toggle("error", error);
}

function showProgress(completed, total) {
  operationProgress.setAttribute("aria-valuenow", completed);
  progressFill.style.transform = `scaleX(${completed / total})`;
}

function updateControls() {
  refresh.disabled = busy;
  if (!activeAction) return;
  const { selected } = sections[activeAction];
  const shownSelected = shown.filter((account) => selected.has(account.id)).length;
  selectShown.checked = shown.length > 0 && shownSelected === shown.length;
  selectShown.indeterminate = shownSelected > 0 && shownSelected < shown.length;
  selectShown.disabled = busy || !shown.length;
  review.disabled = busy || !selected.size;
  search.disabled = busy || !loaded;
  clearSelection.disabled = busy;
  clearSelection.hidden = !selected.size;
  selectionCount.textContent = `${selected.size} selected`;
}

function accountRow(account, selected) {
  const row = rowTemplate.content.cloneNode(true);
  row.firstElementChild.id = `account-${account.id}`;
  const checkbox = row.querySelector("input");
  checkbox.checked = selected.has(account.id);
  checkbox.disabled = busy;
  checkbox.setAttribute("aria-label", `Select @${account.login}`);
  checkbox.addEventListener("change", () => {
    if (checkbox.checked) selected.add(account.id);
    else selected.delete(account.id);
    updateControls();
  });
  const profile = row.querySelector("a");
  profile.href = `https://github.com/${encodeURIComponent(account.login)}`;
  profile.textContent = `@${account.login}`;
  row.querySelector(".avatar span").textContent = account.login.slice(0, 1).toUpperCase();
  if (account.avatar) {
    const image = row.querySelector("img");
    image.addEventListener("load", () => { image.classList.add("loaded"); }, { once: true });
    image.src = account.avatar;
  }
  return row;
}

function renderAccounts() {
  if (!activeAction) return;
  const { accounts, selected } = sections[activeAction];
  const term = search.value.trim().replace(/^@/, "").toLowerCase();
  shown = accounts.filter((account) => account.login.toLowerCase().includes(term));
  accountsList.replaceChildren(...shown.map((account) => accountRow(account, selected)));
  updateListSummary();
}

function updateListSummary() {
  const section = sections[activeAction];
  empty.hidden = !loaded || shown.length > 0;
  empty.textContent = section.accounts.length ? "No accounts match your search." : section.emptyMessage;
  updateControls();
}

function updateCounts() {
  for (const [action, section] of Object.entries(sections)) {
    if (loaded) byId(`${action}-count`).textContent = amount(section.accounts.length, "account");
  }
  accountCount.textContent = loaded && activeAction ? amount(sections[activeAction].accounts.length, "account") : "";
}

function styleAction(button, label) {
  button.textContent = label;
  button.classList.toggle("danger", activeAction === "unfollow");
  button.classList.toggle("primary", activeAction === "follow");
}

function renderPage() {
  const requested = window.location.hash.slice(1);
  activeAction = Object.hasOwn(sections, requested) ? requested : null;
  const section = sections[activeAction];
  home.hidden = Boolean(section);
  backHome.hidden = !section;
  sectionPage.hidden = !section;
  pageTitle.textContent = section?.title ?? "Review your GitHub connections";
  if (confirmation.open) confirmation.close();
  if (section) {
    search.value = section.query;
    accountsList.setAttribute("aria-label", section.title);
    styleAction(review, `${section.label} selected`);
    renderAccounts();
  }
  updateCounts();
}

function setBusy(value) {
  busy = value;
  for (const checkbox of accountsList.querySelectorAll("input")) checkbox.disabled = busy;
  updateControls();
}

function applyAccounts(result) {
  if (!result.sections) throw new Error("Restart the UI server to load both sections.");
  loaded = true;
  for (const [action, section] of Object.entries(sections)) {
    section.accounts = result.sections[action];
    const available = new Set(section.accounts.map((account) => account.id));
    for (const ident of section.selected) {
      if (!available.has(ident)) section.selected.delete(ident);
    }
  }
  owner.textContent = `@${result.login}`;
  owner.hidden = false;
  updateCounts();
  renderAccounts();
}

async function jsonResult(response) {
  const result = await response.json();
  if (!response.ok) throw new Error(result.error);
  return result;
}

async function loadAccounts() {
  setBusy(true);
  operationProgress.hidden = true;
  empty.hidden = true;
  showFeedback(loaded ? "Refreshing both lists…" : "Loading accounts…");
  try {
    applyAccounts(await jsonResult(await fetch("/api/accounts")));
    showFeedback("");
  } catch (error) {
    showFeedback(error.message, true);
    if (loaded) renderAccounts();
    else {
      for (const action of Object.keys(sections)) byId(`${action}-count`).textContent = "Unavailable";
    }
  } finally {
    setBusy(false);
  }
}

function confirmSelection() {
  const section = sections[activeAction];
  const targets = section.accounts.filter((account) => section.selected.has(account.id));
  if (!targets.length || busy) return;
  byId("confirmation-title").textContent = `${section.label} ${amount(targets.length, "account")}?`;
  styleAction(confirm, section.label);
  const names = targets.map((account) => {
    const row = document.createElement("li");
    row.textContent = `@${account.login}`;
    return row;
  });
  byId("confirmation-list").replaceChildren(...names);
  confirmation.showModal();
}

function removeAccount(action, ident) {
  const section = sections[action];
  section.accounts = section.accounts.filter((account) => account.id !== ident);
  section.selected.delete(ident);
  updateCounts();
  if (activeAction === action) {
    shown = shown.filter((account) => account.id !== ident);
    byId(`account-${ident}`)?.remove();
    updateListSummary();
  }
}

async function requestSelection(action, ids, onRemoval) {
  const contentType = "application/x-ndjson";
  const response = await fetch(`/api/${action}`, {
    method: "POST",
    headers: { "Accept": contentType, "Content-Type": "application/json" },
    body: JSON.stringify(ids),
  });
  if (!response.headers.get("Content-Type")?.startsWith(contentType)) return jsonResult(response);

  const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
  let pending = "";
  while (true) {
    const { value, done } = await reader.read();
    if (done) throw new Error("GitHub’s update could not be confirmed.");
    const lines = (pending + value).split("\n");
    pending = lines.pop();
    for (const line of lines) {
      const event = JSON.parse(line);
      if (event.error) throw new Error(event.error);
      if (!event.removed_id) return event;
      onRemoval(event.removed_id);
    }
  }
}

async function updateSelected() {
  const action = activeAction;
  const section = sections[action];
  const ids = section.accounts.filter((account) => section.selected.has(account.id)).map((account) => account.id);
  confirmation.close();
  if (!ids.length || busy) return;
  setBusy(true);
  showFeedback(`${section.ongoing} ${amount(ids.length, "account")}…`);
  clearTimeout(hideProgressTimer);
  operationProgress.setAttribute("aria-label", `${section.label} progress`);
  operationProgress.setAttribute("aria-valuemax", ids.length);
  operationProgress.classList.add("running");
  showProgress(0, ids.length);
  operationProgress.hidden = false;
  try {
    let completed = 0;
    const result = await requestSelection(action, ids, (ident) => {
      removeAccount(action, ident);
      completed += 1;
      showFeedback(`${section.completed} ${completed} of ${ids.length}…`);
      showProgress(completed, ids.length);
    });
    showProgress(result.removed.length, ids.length);
    applyAccounts(result);
    const messages = [`${section.completed} ${amount(result.removed.length, "account")}.`];
    if (result.skipped.length) {
      messages.push(`Skipped ${amount(result.skipped.length, "account")} no longer in this list.`);
    }
    if (result.failure) {
      messages.push(`Stopped at @${result.failure.login}. ${result.failure.message}`);
    }
    showFeedback(messages.join(" "), Boolean(result.failure));
  } catch (error) {
    showFeedback(`${error.message} Refresh to check the latest account lists.`, true);
  } finally {
    operationProgress.classList.remove("running");
    hideProgressTimer = setTimeout(() => { operationProgress.hidden = true; }, 500);
    setBusy(false);
  }
}

window.addEventListener("hashchange", () => {
  renderPage();
  pageTitle.focus();
});
search.addEventListener("input", () => {
  sections[activeAction].query = search.value;
  renderAccounts();
});
refresh.addEventListener("click", loadAccounts);
review.addEventListener("click", confirmSelection);
selectShown.addEventListener("change", () => {
  const { selected } = sections[activeAction];
  for (const account of shown) {
    if (selectShown.checked) selected.add(account.id);
    else selected.delete(account.id);
  }
  renderAccounts();
});
clearSelection.addEventListener("click", () => {
  sections[activeAction].selected.clear();
  renderAccounts();
  selectShown.focus();
});
byId("cancel").addEventListener("click", () => confirmation.close());
confirm.addEventListener("click", updateSelected);
renderPage();
loadAccounts();
