/* Optional local UI helpers. No network requests, storage or policy evaluation. */
(function () {
  "use strict";
  function generateArn(arn, kind, key) {
    if (!arn) return "";
    if (kind === "object") {
      if (!key || !key.trim()) return "";
      const value = arn + "/" + key;
      return value.length <= 1200 ? value : "";
    }
    return arn;
  }
  function scopedArn(arn, kind, scope, key) {
    if (kind !== "bucket") return generateArn(arn, "fixed", "");
    if (scope === "bucket") return arn;
    if (scope === "all") return arn ? arn + "/*" : "";
    if (scope === "object") return generateArn(arn, "object", key);
    return "";
  }
  function matchesOption(option, query) {
    return (option.textContent + " " + option.value).toLowerCase().includes(query.trim().toLowerCase());
  }
  function matchesInventory(text, search, service, selected) {
    return (!selected || service === selected) &&
      text.toLowerCase().includes(search.trim().toLowerCase());
  }
  if (typeof module !== "undefined" && module.exports) {
    module.exports = {generateArn, scopedArn, matchesOption, matchesInventory};
  }
  if (typeof document === "undefined") return;
  // Local filtering/preview controls live inside forms but must not submit them.
  // Named server-side search forms (such as the ticket catalog) are unaffected.
  function preventImplicitSubmit(event) {
    if (event.key === "Enter" && !event.isComposing) event.preventDefault();
  }
  // Section links to native disclosures should also reveal their contents.
  function revealTarget() {
    let id;
    try { id = decodeURIComponent(window.location.hash.slice(1)); } catch { return; }
    const section = document.getElementById(id);
    if (section?.matches("details.iam-section")) section.open = true;
    if (section?.matches(".resource-target")) {
      for (let parent = section.parentElement; parent; parent = parent.parentElement) {
        if (parent.matches("details")) parent.open = true;
      }
      section.scrollIntoView({block:"center"});
    }
  }
  revealTarget();
  window.addEventListener("hashchange", revealTarget);
  for (const link of document.querySelectorAll('.network-jump a[href^="#"]')) {
    link.addEventListener("click", () => {
      const section = document.getElementById(link.getAttribute("href").slice(1));
      if (section?.matches("details.iam-section")) section.open = true;
    });
  }

  async function copyText(value, status) {
    try {
      await navigator.clipboard.writeText(value);
      status.textContent = "Copied.";
    } catch {
      status.textContent = "Clipboard unavailable. Select and copy the displayed value manually.";
    }
  }
  for (const button of document.querySelectorAll("[data-copy]")) {
    const status = document.createElement("span");
    status.className = "muted-copy copy-status";
    status.setAttribute("role", "status");
    button.after(status);
    button.hidden = false;
    button.addEventListener("click", () => copyText(button.dataset.copy, status));
  }
  // Search native selects without submitting or changing the current selection.
  // Keep the selected option and placeholder even when they don't match.
  for (const select of document.querySelectorAll("[data-search-select]")) {
    const label = select.closest("label");
    if (!label || select.options.length < 2) continue;
    const options = [...select.options];
    const wrapper = document.createElement("div");
    wrapper.className = "select-search";
    const searchLabel = document.createElement("label");
    searchLabel.textContent = "Search " + select.dataset.searchSelect;
    const search = document.createElement("input");
    search.type = "search";
    search.placeholder = "Name or ID";
    searchLabel.append(search);
    const status = document.createElement("span");
    status.className = "muted-copy";
    status.setAttribute("role", "status");
    wrapper.append(searchLabel, status);
    label.before(wrapper);
    function filter() {
      const current = select.value;
      const matches = options.filter(o => o.value && matchesOption(o, search.value));
      select.replaceChildren(...options.filter(o => !o.value || o.value === current || matches.includes(o)));
      select.value = current;
      status.textContent = matches.length + " matching options" +
        (current && !matches.some(o => o.value === current) ? " · Current selection retained" : "");
    }
    search.addEventListener("input", filter);
    search.addEventListener("keydown", preventImplicitSubmit);
    select.addEventListener("change", filter);
    filter();
  }

  document.addEventListener("submit", (event) => {
    const form = event.target;
    const button = event.submitter;
    const message = button?.dataset.confirm || form.dataset.confirm;
    if (message && !window.confirm(message)) event.preventDefault();
  });
  for (const helper of document.querySelectorAll("[data-arn-helper]")) {
    const find = selector => helper.querySelector(selector);
    const service = find("[data-arn-service]"), choice = find("[data-arn-choice]");
    const resourceWrap = find("[data-arn-resource-wrap]");
    const count = find("[data-arn-count]"), scope = find("[data-arn-scope]");
    const scopeWrap = find("[data-arn-scope-wrap]"), broad = find("[data-arn-broad]");
    const keyWrap = find("[data-arn-key-wrap]"), key = find("[data-arn-key]");
    const preview = find("[data-arn-preview]"), use = find("[data-arn-use]");
    const copy = find("[data-arn-copy]"), status = find("[data-arn-copy-status]");
    const input = helper.closest("form").querySelector('[name="resource"]');
    const options = [...choice.options], placeholder = options[0];
    function update() {
      const kind = choice.selectedOptions[0]?.dataset.kind;
      scopeWrap.hidden = kind !== "bucket" || resourceWrap.hidden;
      keyWrap.hidden = scopeWrap.hidden || scope.value !== "object";
      const arn = service.value === "all" ? "*" :
        resourceWrap.hidden ? "" : scopedArn(choice.value, kind, scope.value, key.value);
      preview.textContent = arn || (!service.value ? "Choose a service" :
        !choice.value ? "Choose a resource" : !scope.value ? "Choose a resource scope" :
        "Enter an object key or prefix pattern");
      use.disabled = copy.disabled = !arn;
      status.textContent = "";
      return arn;
    }
    function changeService() {
      resourceWrap.hidden = !service.value || service.value === "all";
      broad.hidden = service.value !== "all";
      const available = options.filter(o => o.dataset.service === service.value);
      choice.replaceChildren(placeholder, ...available);
      choice.value = ""; scope.value = ""; key.value = "";
      count.textContent = available.length + (available.length === 1 ? " resource available" : " resources available");
      choice.disabled = available.length === 0;
      update();
    }
    service.addEventListener("change", changeService);
    choice.addEventListener("change", () => { scope.value = ""; key.value = ""; update(); });
    scope.addEventListener("change", () => { key.value = ""; update(); });
    key.addEventListener("input", update);
    key.addEventListener("keydown", preventImplicitSubmit);
    use.addEventListener("click", () => {
      const arn = update();
      if (arn) { input.value = arn; status.textContent = "ARN inserted. Policy not created."; input.focus(); }
    });
    copy.addEventListener("click", () => { const arn = update(); if (arn) copyText(arn, status); });
    helper.hidden = false;
    changeService();
  }
  for (const panel of document.querySelectorAll("[data-inventory-filter]")) {
    const controls = panel.querySelector("[data-filter-controls]");
    const search = controls.querySelector("[data-filter-search]");
    const service = controls.querySelector("[data-filter-service]");
    const rows = [...panel.querySelectorAll("[data-filter-row]")];
    const count = controls.querySelector("[data-filter-count]");
    const empty = panel.querySelector("[data-filter-empty]");
    function refresh() {
      let visible = 0;
      for (const row of rows) {
        const match = matchesInventory(row.textContent, search.value, row.dataset.service || "", service?.value || "");
        row.hidden = !match;
        if (match) visible++;
      }
      count.textContent = visible + " of " + rows.length + " shown";
      empty.hidden = visible !== 0 || rows.length === 0;
    }
    search.addEventListener("input", refresh);
    search.addEventListener("keydown", preventImplicitSubmit);
    if (service) service.addEventListener("change", refresh);
    controls.querySelector("[data-filter-clear]").addEventListener("click", () => {
      search.value = ""; if (service) service.value = ""; refresh(); search.focus();
    });
    controls.hidden = false;
    refresh();
  }
  for (const picker of document.querySelectorAll("[data-action-picker]")) {
    const options = [...picker.querySelectorAll("[data-action-option]")];
    const inputs = options.map(option => option.querySelector("input"));
    const count = picker.querySelector("[data-action-count]");
    const search = picker.querySelector("[data-action-search]");
    const empty = picker.querySelector("[data-action-empty]");
    const error = picker.closest("form").querySelector("[data-action-error]");
    function updateSelection() {
      const selected = inputs.filter(input => input.checked).length;
      count.textContent = selected + " selected";
      if (selected) error.hidden = true;
      return selected;
    }
    function filterActions() {
      let matches = 0;
      for (let index = 0; index < options.length; index++) {
        const match = inputs[index].value.toLowerCase().includes(search.value.trim().toLowerCase());
        options[index].hidden = !match;
        if (match) matches++;
      }
      empty.hidden = matches !== 0;
    }
    picker.querySelector("[data-action-search-wrap]").hidden = false;
    for (const input of inputs) input.addEventListener("change", updateSelection);
    search.addEventListener("input", filterActions);
    search.addEventListener("keydown", preventImplicitSubmit);
    picker.closest("form").addEventListener("submit", event => {
      if (!updateSelection()) {
        event.preventDefault();
        picker.open = true;
        error.hidden = false;
        search.focus();
      }
    });
    updateSelection();
    filterActions();
  }

}());
