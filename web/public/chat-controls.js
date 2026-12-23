import { icon, option, providers, safe } from "./layout.js";

// Each provider keeps its own model.
export const hasModelChoice = (prefs) => Object.hasOwn(providers, prefs.vessel);

export const modelLabel = (prefs) => prefs[prefs.vessel + "_model"] || "Choose a model";

export function modelPicker(dialog, prefs, listModels, apply) {
  if (dialog.open || !hasModelChoice(prefs)) return;
  const model = prefs[prefs.vessel + "_model"] || "";
  dialog.innerHTML = `<form method="dialog" class="model-dialog">
    <h2 id="model-chat-title">${safe(providers[prefs.vessel])}</h2>
    <label for="model-chat-choice">Model</label>
    <div class="choice"><select id="model-chat-choice">
      ${model ? option(`model:${model}`, model) : ""}
      ${option("custom", "Enter a model ID…")}
    </select>${icon("caret-down")}</div>
    <label hidden>Model ID<input id="model-chat-custom" maxlength="180" spellcheck="false" autocomplete="off" value="${safe(model)}"></label>
    <button type="button" class="soft" id="model-chat-list">Load models</button>
    <p class="dialog-detail" id="model-chat-note" role="status"></p>
    <div class="button-row"><button class="soft push" type="button" value="cancel">Cancel</button><button class="primary" type="submit" value="apply">Use model</button></div>
  </form>`;
  const form = dialog.querySelector("form");
  const select = form.querySelector("select");
  const custom = form.querySelector("input");
  const load = form.querySelector("#model-chat-list");
  const note = form.querySelector("#model-chat-note");
  const save = form.querySelector('[value="apply"]');
  form.querySelector('[value="cancel"]').onclick = () => dialog.close();
  select.onchange = () => {
    const isCustom = select.value === "custom";
    custom.closest("label").hidden = !isCustom;
    custom.required = isCustom;
    if (isCustom) custom.focus();
  };
  select.onchange();
  load.onclick = async () => {
    load.disabled = true;
    note.textContent = "Looking up models…";
    try {
      const { models } = await listModels();
      if (!form.isConnected) return;
      const present = new Set([...select.options].map((item) => item.value));
      for (const name of models || []) {
        const id = `model:${name}`;
        if (!present.has(id)) {
          select.lastElementChild.insertAdjacentHTML(
            "beforebegin",
            option(id, name),
          );
          present.add(id);
        }
      }
      note.textContent = models?.length
        ? ""
        : "No model list returned. Enter a model ID if you know it.";
    } catch (error) {
      if (form.isConnected) note.textContent = String(error?.message || error);
    } finally {
      load.disabled = false;
    }
  };
  form.onsubmit = async (event) => {
    event.preventDefault();
    if (save.disabled) return;
    const id = select.value;
    save.disabled = true;
    note.textContent = "";
    try {
      await apply("model", id === "custom" ? custom.value.trim() : id.slice(6));
      dialog.close();
    } catch (error) {
      note.textContent = String(error?.message || error);
    } finally {
      save.disabled = false;
    }
  };
  dialog.setAttribute("aria-labelledby", "model-chat-title");
  dialog.onclose = () => {
    dialog.removeAttribute("aria-labelledby");
    dialog.replaceChildren();
  };
  dialog.showModal();
}
