// serve/web/chats-ui.js - the chat history on the page: the saved-chats list, and edit / regenerate / go back / branch / undo.
// One design for the proposals in PRs #1787 (list), #2615 (edit, regenerate, undo) and issue #3823 (rewind asks: here or a branch);
// the pure part is serve/web/history.js, the browser store is serve/web/chatstore.js.
//
// Both are opt-in (Chat settings > Chats) and off by default: off, the page keeps the one chat it always had, with "New chat"
// clearing it (and an Undo). Nothing here goes to the server.
//
// This file is loaded before app.js and uses its globals when its functions run: $, esc, icon, node, toast, store, settings,
// messages, attachments, busy, pending, setBusy, renderChat, renderAttachments, autosize, generateReply, releasePending.
// app.js calls initChats() once, from start().
"use strict";

const H = StrataHistory;
const untitled = () => tr("chat.untitled", "New chat");
const node = (tag, cls, text) => {
  const n = document.createElement(tag);
  if (cls) n.className = cls;
  if (text != null) n.textContent = text;
  return n;
};

// ------------------------------------------------------------------ state
let listOn = false;                  // the saved-chats list is on
let chats = [], chat = null, chatId = "";
let sidebarQuery = "", sidebarOpen = true;
let undoState = null;                // one change, in memory until a new question, another chat or a reload
let panel = null;                    // the open "Rewind to here" panel or answer editor: {kind, index, el}
const chatStore = StrataChatStore.createChatStore({
  onProblem(kind) {
    toast("warn", tr("store.title", "Chat list not saved"), kind === "memory"
      ? tr("store.memory", "This browser will not keep the chat list. It stays in memory until you close the page.")
      : kind === "quota" ? tr("store.quota", "This browser cannot keep more. The chats on the screen are still there.")
      : tr("store.failed", "The chat list could not be saved. The chats on the screen are still there."), 6000);
  },
});

// the open chat's messages are the page's `messages`; with the list on they are also the chat's, the same array
function setMessages(next) {
  messages = next;
  if (chat) chat.messages = next;
}
let singleSaveFailed = false;
function saveSingleChat(leavingList = false) {
  if (store.set("chat", H.cleanMessages(messages)) !== false) {
    singleSaveFailed = false;
    return true;
  }
  if (leavingList || !singleSaveFailed) {
    toast("warn", t8Text("对话未保存", "Chat not saved"), leavingList
      ? t8Text("浏览器未能保存当前对话，已保留对话列表。", "Could not save this chat. The chat list is still on.")
      : t8Text("当前更改仅保留在本页，请在刷新前导出对话。", "Changes are only on this page. Export the chat before reloading."), 6000);
  }
  singleSaveFailed = true;
  return false;
}
function saveChat() {
  if (!listOn) { saveSingleChat(); return; }
  chat.time = Date.now();
  chatStore.put(H.cleanChat(chat));
  renderSidebar();
}
function stillWriting() { toast("warn", tr("busy.stillWriting", "Still writing"), tr("busy.stopFirst", "Stop the answer first.")); }

// ------------------------------------------------------------------ the saved-chats list (#1787)
// Turning the list on: the chat on the screen becomes the first record. Only when the switch is flipped in this visit: on a page
// load the list is the list, so a fresh chat stays empty and the single chat of before ("strata.chat") is read once, when the
// store is empty.
async function openChats(fromScreen) {
  await chatStore.start();
  const records = await chatStore.all();
  if (fromScreen?.branchSource && (historyLocked() || listOn || messages !== fromScreen.branchSource ||
      messages.at(-1) !== fromScreen.last)) return null;
  return chatStore.usable ? records : chats.slice();
}
let chatListRequest = 0;
// Expanding tool output is a display preference, not an edit to the conversation.
function comparableMessages(items) {
  return JSON.stringify(H.cleanMessages(items).map(m => Array.isArray(m.tools)
    ? {...m, tools: m.tools.map(tool => {
        const copy = {...tool};
        delete copy.open;
        return copy;
      })}
    : m));
}
async function setChatList(on, fromScreen) {
  const request = ++chatListRequest;
  // Don't detach the only live copy from its list if the single-chat write fails.
  if (!on && !saveSingleChat(true)) return false;
  if (on) {
    const records = await openChats(fromScreen);
    if (!records || request !== chatListRequest) return false;
    // IndexedDB stores names only. Keep this tab's live attachments on an
    // off/on toggle, but let other tabs' updates and deletions win.
    if (fromScreen && chatStore.usable) {
      const live = new Map(chats.map(c => [c.id, c]));
      for (const record of records) {
        const prior = live.get(record.id);
        if (prior && prior.time === record.time &&
            prior.messages.some(m => m.files?.length || m.images?.length || m.videos?.length) &&
            comparableMessages(prior.messages) === comparableMessages(record.messages)) {
          record.messages = prior.messages;
        }
      }
    }
    chats = records;
    // localStorage is shared by tabs. Re-enable the list on this tab's own chat.
    const activeId = fromScreen && chatId ? chatId : store.get("chatId", chatId);
    const last = chats.find((c) => c.id === activeId);
    if (fromScreen) {
      // The single chat can have changed while the list was off. Preserve both
      // versions, but do not make a duplicate on an unchanged off/on toggle.
      const same = last && comparableMessages(last.messages) === comparableMessages(messages);
      chat = same ? last : H.newChat();
      chat.messages = messages;  // keep live attachments; the store only gets names
    } else {
      chat = last || chats[0] || H.newChat();
      if (!chats.length && messages.length) {
        chat.messages = messages;
        chat.time = messages.at(-1).time || Date.now();
      }
    }
    if (!chats.includes(chat)) {
      chats.push(chat);
      chatStore.put(H.cleanChat(chat)); // Even a new empty chat can be renamed before its first turn.
    }
    chatId = chat.id;
    store.set("chatId", chatId);
    setMessages(chat.messages);
  }
  listOn = on;
  $("sidebar").hidden = !on;
  $("new-btn").hidden = on;                              // the list has its own New chat
  if (!on) {                                             // off writes the single chat, so a reload shows the chat you were in
    // New turns in single-chat mode must not mutate the old in-memory list.
    if (chat) messages = chat.messages.slice();
    chat = null;
    renderChat();
    return true;
  }
  // A send or edit can begin while IndexedDB is reading. Keep its live DOM node.
  if (busy?.msg || panel) {
    renderSidebar(); renderParent(); syncChatTools(); renderUndoBar();
  } else renderChat();
  return true;
}

function groupName(key) {
  return {today: tr("group.today", "Today"), yesterday: tr("group.yesterday", "Yesterday"), week: tr("group.week", "Previous 7 days"),
          month: tr("group.month", "Previous 30 days"), older: tr("group.older", "Older")}[key];
}
function chatItem(c) {
  const t = H.chatTitle(c, untitled());
  const row = node("div", `chat-item${c.id === chatId ? " on" : ""}`);
  row.dataset.id = c.id;
  row.innerHTML = `<button class="chat-item__title" data-open-chat title="${esc(t)}">${esc(t)}</button>` +
    `<span class="chat-item__actions">` +
    `<button class="st-btn st-btn--icon" data-rename aria-label="${esc(tr("sidebar.rename", "Rename this chat"))}" title="${esc(tr("sidebar.renameShort", "Rename"))}">${icon("edit")}</button>` +
    `<button class="st-btn st-btn--icon" data-delete aria-label="${esc(tr("sidebar.delete", "Delete this chat"))}" title="${esc(tr("sidebar.deleteShort", "Delete"))}">${icon("trash")}</button>` +
    `</span>`;
  return row;
}
function renderSidebar() {
  if (!listOn) return;
  // the search reads every chat's message text, so the whole store is in memory after the first load
  const list = H.filterChats(chats, sidebarQuery, untitled());
  const box = $("sidebar-list");
  box.innerHTML = "";
  if (!list.length) {
    box.appendChild(node("p", "muted small sidebar-empty", sidebarQuery.trim() ? tr("sidebar.noMatch", "No chat matches") : tr("sidebar.none", "No chats yet")));
  } else {
    let group = "";
    for (const c of list) {
      const g = H.groupKey(c.time);
      if (g !== group) { group = g; box.appendChild(node("p", "sidebar-group", groupName(g))); }
      box.appendChild(chatItem(c));
    }
  }
  $("sidebar-foot").textContent = tr("sidebar.foot", {one: "{n} chat · kept in this browser", other: "{n} chats · kept in this browser"}, {n: chats.length});
}

// Merely opening a cached chat must not replace a newer record or undo a deletion in another tab.
function showChat(c, persist = false) {
  clearUndo();
  chat = c; chatId = c.id; messages = c.messages;
  store.set("chatId", chatId);
  if (persist) chatStore.put(H.cleanChat(chat));
  renderChat();
}
function editorBlocksNavigation() {
  if (panel?.kind !== "edit") return false;
  toast("warn", tr("hist.finishFirst", "Finish what is open first"), tr("hist.finishFirstText", "Save it or press Cancel."));
  return true;
}
function openChat(id) {
  if (!listOn) return; // stale toast after the user hid the list
  if (busy) { stillWriting(); return; }
  const c = chats.find((x) => x.id === id);
  if (!c || c === chat || editorBlocksNavigation()) return;
  releasePending();
  closePanel();
  showChat(c);
}
function startChat() {
  if (busy) { stillWriting(); return; }
  if (editorBlocksNavigation()) return;
  if (!messages.length && !chat.parent) { $("input").focus(); return; }          // already a fresh chat
  releasePending();
  closePanel();
  const prev = chatId, c = H.newChat();
  chats.push(c);
  showChat(c, true);
  $("input").focus();
  toast("info", tr("chat.newToast", "New chat"), tr("chat.newToastText", "The one you were in is in the list on the left."), 6000,
        {label: tr("undo", "Undo"), run: () => openChat(prev)});
}
function deleteChat(c) {
  if (busy && c.id === chatId) { stillWriting(); return; }
  const i = chats.indexOf(c), wasOpen = c.id === chatId;
  if (i < 0) return;                                // the list only ever passes a chat it holds
  chats.splice(i, 1);
  chatStore.remove(c.id);                           // the record; the Undo puts it back
  if (wasOpen) {
    releasePending();
    closePanel();
    const fresh = !chats.length;
    if (fresh) chats.push(H.newChat());
    showChat(chats[0], fresh);
  } else { renderSidebar(); renderParent(); }
  const replacement = chat, lastMessage = messages.at(-1);
  toast("info", tr("chat.deleted", "Chat deleted"), H.chatTitle(c, untitled()), 6000, {label: tr("undo", "Undo"), run: () => {
    if (chats.some((item) => item.id === c.id)) return;
    chats.splice(Math.min(i, chats.length), 0, c);
    // Restore the record, never redirect an active reply to the deleted chat.
    if (wasOpen && listOn && chat === replacement && messages.at(-1) === lastMessage && !historyLocked())
      showChat(c, true);
    else {
      chatStore.put(H.cleanChat(c));
      if (listOn) { renderSidebar(); renderParent(); }
    }
  }});
}
// rename: the row turns into a field; Enter or a click outside keeps the name, Escape gives it up
function renameChat(row, c) {
  const title = row.querySelector(".chat-item__title");
  const input = node("input", "st-input chat-item__input");
  input.value = H.chatTitle(c, untitled());
  input.setAttribute("aria-label", tr("sidebar.nameFor", "Name for this chat"));
  title.replaceWith(input);
  input.focus(); input.select();
  let done = false;
  const finish = (keep) => {
    if (done) return;
    done = true;
    if (keep) { c.title = input.value.trim(); chatStore.rename(c.id, c.title); }
    renderSidebar();
  };
  input.addEventListener("keydown", (e) => {
    if (e.key === "Enter") { e.preventDefault(); finish(true); }
    else if (e.key === "Escape") { e.preventDefault(); finish(false); }
  });
  input.addEventListener("blur", () => finish(true));
}
function setSidebar(open, save) {
  sidebarOpen = open;
  $("sidebar").dataset.open = String(open);
  const t = open ? tr("sidebar.collapse", "Collapse the chat list") : tr("sidebar.expand", "Open the chat list");
  $("sidebar-toggle").title = t; $("sidebar-toggle").setAttribute("aria-label", t);
  $("sidebar-toggle").setAttribute("aria-expanded", String(open));
  if (save) store.set("sidebar", open);
}

// a chat that was branched from another says so, and links back while the original is still in the list
function renderParent() {
  const bar = $("chat-parent");
  const p = listOn && chat ? chat.parent : null;
  bar.hidden = !p;
  if (!p) return;
  const alive = chats.some((c) => c.id === p.id);
  bar.innerHTML = "";
  bar.appendChild(node("span", "muted", tr("branch.from", "Branched from “{title}”", {title: p.title})));
  if (alive) {
    const b = node("button", "st-btn st-btn--secondary", tr("branch.open", "Open the original"));
    b.type = "button";
    b.onclick = () => openChat(p.id);
    bar.appendChild(b);
  }
}

// ------------------------------------------------------------------ edit, regenerate, go back (#2615, #3823)
// Every change keeps the messages it replaced for one Undo: a new question, another chat or a reload ends it. The controls
// are off while an answer is written (stop it first), while something is open, and while a message waits to be sent.
const historyLocked = () => !!busy || !!panel || !!pending;
function clearUndo() { undoState = null; renderUndoBar(); }
function renderUndoBar() {
  let el = $("history-undo");
  if (!settings.chatEdit || !undoState) { if (el) el.remove(); return; }
  if (!el) {
    el = node("div", "history-undo");
    el.id = "history-undo";
    el.setAttribute("role", "status");
    el.innerHTML = "<span></span><button type=\"button\" class=\"st-btn st-btn--secondary\"></button>";
    el.querySelector("button").onclick = undoHistory;
    $("composer").before(el);
  }
  el.querySelector("span").textContent = undoState.text;
  el.querySelector("button").textContent = tr("undo", "Undo");
  el.querySelector("button").disabled = historyLocked();
}
// replace the messages with `next`; text says what happened, for the Undo bar
function commit(next, text) {
  undoState = {messages, text, inserted: undefined, draftBefore: null};
  setMessages(next);
  saveChat();
  renderChat();
  return undoState;
}
function undoHistory() {
  if (!settings.chatEdit || !undoState || historyLocked()) return false;
  const u = undoState;
  setMessages(u.messages);
  // Keep later edits, including an attachment-only change with identical text.
  if (u.draftBefore && $("input").value === u.inserted &&
      attachments.length === u.insertedFiles.length && attachments.every((a, i) => a === u.insertedFiles[i])) {
    $("input").value = u.draftBefore.text;
    attachments = u.draftBefore.attachments;
    renderAttachments(); autosize();
  }
  undoState = null;
  saveChat();
  renderChat();
  $("input").focus();
  return true;
}
const hiddenText = (n) => tr("hist.hidden", {one: "{n} message hidden", other: "{n} messages hidden"}, {n});

let openingBranch = false;
function syncChatTools() {
  const locked = historyLocked() || openingBranch;
  $('branch-chat').disabled = $('delete-chat').disabled = locked || !messages.length;
}
function branchWouldReplaceDraft(plan) {
  if (!plan.draft || (!$('input').value && !attachments.length)) return false;
  toast('warn', t8Text('请先发送或清空当前草稿。', 'Send or clear your draft first.'));
  return true;
}
async function quickBranch(i) {
  if (historyLocked() || openingBranch || !messages[i]) return;
  const plan = H.rewind(messages, i);
  if (!plan) return;
  if (branchWouldReplaceDraft(plan)) return;
  if (!listOn) {
    if (!window.confirm(t8Text('创建分支会开启此浏览器的对话列表，保留原对话。继续吗？', 'Enable saved chats in this browser to keep both the original and the branch?'))) return;
    const original = messages, last = messages.at(-1);
    openingBranch = true; syncChatTools();
    try {
      if (!await setChatList(true, {branchSource:original, last})) return;
      settings.chatList = true;
      store.set('sampling', settings);
      $('s-list').setAttribute('aria-checked','true');
      setSidebar(window.innerWidth > 680, false);
    } finally { openingBranch = false; syncChatTools(); }
  }
  if (branchWouldReplaceDraft(plan)) return;
  return makeBranch(plan);
}
// A rejected text request has no generated answer. Let the user retry only
// this last question, without enabling chat editing or changing preferences.
function canRetryWithFit(m, i) {
  return m?.fitRetry === true && m.role === 'assistant' && !!m.error && !m.text && !m.reasoning &&
    i === messages.length - 1 && messages[i] === m && messages[i - 1]?.role === 'user' &&
    health.strata_compact_history === true && !messages.some(turn =>
      turn.files?.length || turn.images?.length || turn.videos?.length || turn.tools?.length || turn.speechPending);
}
function retryWithFit(m, i) {
  if (historyLocked() || !canRetryWithFit(m, i)) return false;
  // Replace only the rejected error bubble. Do not append the question twice.
  setMessages(messages.slice(0, i));
  return generateReply(false, true);
}
function msgActions(m, i) {
  if (busy && busy.msg === m) return null;              // the answer being written has no buttons until it is done
  const row = node("div", "history-actions");
  const lock = historyLocked();
  const add = (label, title, run) => {
    const b = node("button", "st-btn st-btn--secondary", label);
    b.type = "button"; b.title = title; b.disabled = lock; b.onclick = run;
    row.appendChild(b);
  };
  add(t8Text('从此处分支', 'Branch here'), t8Text('保留原对话，从此处继续', 'Continue from here without changing the original'), () => quickBranch(i));
  if (canRetryWithFit(m, i)) {
    add(t8Text('仅本次压缩重试', 'Retry with Auto-fit once'), historyFitHelp(), () => retryWithFit(m, i));
  }
  if (!settings.chatEdit) return row;
  const last = i === messages.length - 1;
  if (m.role === "assistant" || last) {
    add(tr("hist.regenerate", "Regenerate"), tr("hist.regenerateTitle", "Ask for a new answer to this question. Tools may run again."), () => regenerateAt(i));
  }
  if (m.role === "assistant") add(tr("hist.editAnswer", "Edit answer"), tr("hist.editAnswerTitle", "Correct the answer's text. No request is sent."), () => editAnswerAt(i));
  add(tr("hist.rewind", "Rewind to here"), tr("hist.rewindTitle", "Go back to this point in the chat"), () => openRewind(i));
  return row;
}
// true when a history change may start now (and says why not when it may not)
function historyReady() {
  if (!settings.chatEdit) return false;
  if (busy) { stillWriting(); return false; }
  if (panel) { toast("warn", tr("hist.finishFirst", "Finish what is open first"), tr("hist.finishFirstText", "Save it or press Cancel.")); return false; }
  if (pending) { toast("warn", tr("hist.pendingFirst", "A message is waiting"), tr("hist.pendingFirstText", "Send it or take it back first.")); return false; }
  return true;
}
// the action rows under the messages follow the switch, without replacing any message (an answer may be streaming into one)
function syncActions() {
  for (const el of $("chat").querySelectorAll(".st-msg")) {
    const i = +el.dataset.i;
    const old = el.querySelector(".history-actions");
    if (old) old.remove();
    const row = messages[i] ? msgActions(messages[i], i) : null;
    if (row) el.appendChild(row);
  }
}
function closePanel() {
  if (!panel) return;
  const {el} = panel;
  const open = el.querySelector(".history-panel, .history-editor");
  if (open) open.remove();
  delete el.dataset.editing;
  panel = null;
  setBusy(!!busy);
}
function regenerateAt(i) {
  if (!historyReady()) return false;
  const plan = H.regenerate(messages, i);
  if (!plan) return false;
  if (messages[plan.keep.length - 1]?.speechPending) {
    toast("warn", t8Text("对白准备未完成", "Speech preparation did not finish"),
          t8Text("请先修正字幕或检查转录设置，重新附加视频后再发送。",
                 "Check the subtitles or transcription settings, then attach the video again and send."), 7000);
    return false;
  }
  if (H.regenerationLostAttachments(messages[plan.keep.length - 1])) {
    toast("warn", tr("hist.lostTitle", "Attachments need to be added again"), tr("hist.lostText", "This browser kept their names, not their contents. Start a new chat and attach them again."), 7000);
    return false;
  }
  commit(plan.keep, tr("hist.replaced", "The answer was replaced"));
  return generateReply();
}

// edit an answer: its text, in place. The old thinking and tool calls go, and so do the messages after it.
function editAnswerAt(i) {
  if (!historyReady() || !messages[i]) return false;
  const m = messages[i], el = $("chat").querySelector(`[data-i="${i}"]`);
  const later = messages.length - i - 1;
  const box = node("div", "history-editor");
  box.innerHTML = "<label></label><textarea class=\"st-input\" rows=\"6\"></textarea><p class=\"muted small\"></p>" +
    "<div class=\"history-editor__actions\"><button type=\"button\" class=\"st-btn st-btn--primary\" data-edit-save></button>" +
    "<button type=\"button\" class=\"st-btn st-btn--secondary\" data-edit-cancel></button></div>";
  const label = tr("hist.editLabel", "Edit the answer");
  box.querySelector("label").textContent = label;
  const input = box.querySelector("textarea");
  input.setAttribute("aria-label", label);
  input.value = m.text || "";
  box.querySelector("p").textContent = (later ? tr("hist.editRemoves", {one: "Saving hides the {n} message after it. ", other: "Saving hides the {n} messages after it. "}, {n: later}) : "") +
    tr("hist.editNote", "The answer's old thinking and tool calls are removed. No request is sent.");
  const save = box.querySelector("[data-edit-save]");
  save.textContent = tr("hist.save", "Save");
  box.querySelector("[data-edit-cancel]").textContent = tr("cancel", "Cancel");
  save.onclick = () => saveAnswerEdit(i, input.value);
  box.querySelector("[data-edit-cancel]").onclick = closePanel;
  input.onkeydown = (e) => {
    if (e.key === "Escape") { e.preventDefault(); e.stopPropagation(); closePanel(); }
    if (e.key === "Enter" && (e.ctrlKey || e.metaKey) && !e.isComposing) { e.preventDefault(); save.click(); }
  };
  el.dataset.editing = "true";
  el.appendChild(box);
  panel = {kind: "edit", index: i, el};
  setBusy(!!busy);
  input.focus();
  input.scrollIntoView({block: "nearest"});
  return true;
}
function saveAnswerEdit(i, text) {
  if (busy || !panel || panel.kind !== "edit" || panel.index !== i) return false;
  if (typeof text !== "string" || !text.trim()) { toast("warn", tr("hist.empty", "The answer is empty"), tr("hist.emptyText", "Write something before saving.")); return false; }
  const plan = H.editAnswer(messages, i, text, tr("hist.edited", "Edited"));
  if (!plan) return false;
  closePanel();
  commit(plan.keep, plan.hidden ? tr("hist.editedHidden", {one: "Answer edited, {n} message hidden", other: "Answer edited, {n} messages hidden"}, {n: plan.hidden})
                                : tr("hist.editedOnly", "Answer edited"));
  return true;
}

// "Rewind to here" asks what to do (#3823): go back HERE (this chat, with an Undo) or BRANCH (a new chat, this one stays)
function openRewind(i) {
  if (!historyReady() || !messages[i]) return false;
  const m = messages[i], el = $("chat").querySelector(`[data-i="${i}"]`);
  const user = m.role === "user";
  const box = node("div", "history-panel");
  box.setAttribute("role", "group");
  box.setAttribute("aria-label", tr("rewind.title", "Rewind to here"));
  const choice = (label, text, run, primary) => {
    const row = node("div", "history-choice");
    const b = node("button", `st-btn ${primary ? "st-btn--primary" : "st-btn--secondary"}`, label);
    b.type = "button"; b.onclick = run;
    row.appendChild(b);
    row.appendChild(node("span", "muted small", text));
    box.appendChild(row);
  };
  choice(user ? tr("rewind.hereUser", "Edit and send again here") : tr("rewind.hereAnswer", "Continue from here"),
         user ? tr("rewind.hereUserText", "Hides this message and the ones after it, and puts your message in the box below. Undo brings them back.")
              : tr("rewind.hereAnswerText", "Hides the messages after this answer. Undo brings them back."),
         () => rewindHere(i), true);
  if (listOn) {
    choice(tr("rewind.branch", "Branch from here"),
           user ? tr("rewind.branchUserText", "Starts a new chat with the messages before this one, and puts your message in its box. This chat stays as it is.")
                : tr("rewind.branchAnswerText", "Starts a new chat with the messages up to this answer. This chat stays as it is."),
           () => branchHere(i), false);
  } else {
    box.appendChild(node("p", "muted small", tr("rewind.noList", "To start a new chat from here instead, turn on Saved chats in Chat settings.")));
  }
  const cancel = node("button", "st-btn st-btn--secondary", tr("cancel", "Cancel"));
  cancel.type = "button"; cancel.onclick = closePanel;
  box.appendChild(cancel);
  box.onkeydown = (e) => { if (e.key === "Escape") { e.preventDefault(); closePanel(); } };
  el.appendChild(box);
  panel = {kind: "rewind", index: i, el};
  setBusy(!!busy);
  box.querySelector("button").focus();
  box.scrollIntoView({block: "nearest"});
  return true;
}
function fillBox(draft) {
  $("input").value = draft.text;
  attachments = [...draft.images, ...(draft.videos || []), ...draft.files];
  renderAttachments();
  autosize();
  if (draft.lost) toast("warn", tr("hist.lostTitle", "Attachments need to be added again"), tr("hist.lostText2", "This browser kept their names, not their contents. Attach them again."), 7000);
}
function rewindHere(i) {
  if (!settings.chatEdit || busy || pending || !panel || panel.kind !== "rewind") return false;     // called from the open panel
  const plan = H.rewind(messages, i);
  if (!plan) return false;
  // An in-flight reader can resolve only while its placeholder is in the composer.
  if (plan.draft && attachments.some(a => a.kind === 'file_pending' || a.kind === 'video_pending')) {
    toast('warn', t8Text('请等待附件处理完成，或先移除附件。', 'Wait for attachments to finish or remove them first.'));
    return false;
  }
  const draftBefore = {text: $("input").value, attachments: attachments.slice()};
  closePanel();
  const u = commit(plan.keep, plan.hidden ? hiddenText(plan.hidden) : tr("hist.nothingHidden", "Back at this message"));
  if (plan.draft) {
    u.draftBefore = draftBefore;
    fillBox(plan.draft);
    u.inserted = $("input").value;
    u.insertedFiles = attachments.slice();
  }
  $("input").focus();
  return true;
}
function branchHere(i) {
  if (!listOn || busy || pending || !panel || panel.kind !== "rewind") return false;
  const plan = H.rewind(messages, i);
  if (!plan || branchWouldReplaceDraft(plan)) return false;
  closePanel();
  return makeBranch(plan);
}
function makeBranch(plan) {
  const prev = chatId;
  const c = H.branch(chat, plan.keep, plan.keep.length, tr("branch.title", "Branch of {title}", {title: H.chatTitle(chat, untitled())}));
  chats.push(c);
  showChat(c, true);
  if (plan.draft) fillBox(plan.draft);
  $("input").focus();
  toast("info", tr("branch.started", "Branch started"), tr("branch.startedText", "The chat you were in is unchanged, in the list on the left."), 8000,
        {label: tr("branch.back", "Back to it"), run: () => openChat(prev)});
  return true;
}

// ------------------------------------------------------------------ wiring (called once by app.js)
function initChats() {
  $('branch-chat').onclick = () => quickBranch(messages.length - 1);
  $('delete-chat').onclick = () => {
    if (historyLocked() || openingBranch || !messages.length) return;
    if (!window.confirm(t8Text('删除当前对话？其他对话和已有分支不会被删除。', 'Delete this chat? Other chats and existing branches will be kept.'))) return;
    if (listOn) deleteChat(chat);
    else $('new-btn').click();
  };
  $("sidebar-toggle").onclick = () => setSidebar(!sidebarOpen, true);
  $("sidebar-new").onclick = startChat;
  $("sidebar-search").addEventListener("input", () => { sidebarQuery = $("sidebar-search").value; renderSidebar(); });
  $("sidebar-list").addEventListener("click", (e) => {
    // a click inside the rename field is caret placement, not a click on the row: the row's handler would open the chat,
    // which re-renders the list and takes the field away mid-click
    if (e.target.closest(".chat-item__input")) return;
    const row = e.target.closest(".chat-item");
    if (!row) return;
    const c = chats.find((x) => x.id === row.dataset.id);
    if (!c) return;
    if (e.target.closest("[data-delete]")) {
      if (historyLocked() || openingBranch) return;
      if (window.confirm(t8Text('删除这条对话？其他分支将保留。', 'Delete this chat? Other branches will be kept.'))) deleteChat(c);
      return;
    }
    if (e.target.closest("[data-rename]")) { renameChat(row, c); return; }
    openChat(c.id);
  });
  // a narrow screen starts with the list closed so the chat has room
  setSidebar(store.get("sidebar", true) && !matchMedia("(max-width: 760px)").matches, false);
}
