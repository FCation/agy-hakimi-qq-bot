"use strict";

const sections = ["scope", "message_filters", "group_chat", "group_rates", "poke_rates", "poke_replies", "permissions", "persona", "memory", "media", "model", "webproxy", "context", "session"];
const roles = ["admin", "member", "autonomous"];
const state = new Map();
const status = document.querySelector("#status");
const group = document.querySelector("#group");
const groupId = document.querySelector("#group-id");
const table = document.querySelector("#permissions-table");
const restart = document.querySelector("#restart");
const chatToggle = document.querySelector("#chat-toggle");
const chatPowerEndpoint = "/api/settings/chat_power";
const rateGroup = document.querySelector("#rate-group");
const rateGroupId = document.querySelector("#new-rate-group");
const clearRates = document.querySelector("#clear-rate-group");
const rateFields = document.querySelector("#rate-fields");
const rateMediaFields = document.querySelector("#rate-media-fields");
const groupSettings = [...document.querySelectorAll("[data-group-settings]")];
let catalog;

function announce(message, isError = false) {
    status.textContent = message;
    status.dataset.error = isError;
}

async function request(path, options) {
    const response = await fetch(path, options);
    if (response.status === 401) window.location.assign("/login");
    if (!response.headers.get("Content-Type")?.includes("application/json")) {
        throw new Error(response.status === 502 || response.status === 504
            ? "服务器未能及时返回数据，请稍后再试。"
            : "服务器返回了无法读取的数据（HTTP " + response.status + "）。");
    }
    const value = await response.json();
    if (!response.ok) throw new Error(value.error || "请求失败。");
    return {value, revision: response.headers.get("X-Hakimi-Revision")};
}

const samplePokeReplies = document.querySelector("#sample-poke-replies");
const pokeLightStatus = document.querySelector("#poke-light-status");
samplePokeReplies.onclick = async () => {
    const fields = fieldsFor("poke_replies");
    const prompt = fields.elements.namedItem("prompt");
    const replies = fields.elements.namedItem("replies");
    if (!prompt.reportValidity()) return;
    fields.disabled = true;
    pokeLightStatus.textContent = "正在从群聊历史挑选短句…";
    try {
        const {value} = await request("/api/poke-replies/sample", {
            method: "POST",
            headers: {"Content-Type": "application/json"},
            body: JSON.stringify({prompt: prompt.value}),
        });
        if (value.length) replies.value = value.join("\n");
        pokeLightStatus.textContent = value.length
            ? "挑出 " + value.length + " 条历史原句。可修改预览，保存后才替换正在使用的回复池。"
            : "模型没有挑出合适的历史短句，回复池未更改。";
    } catch (error) {
        pokeLightStatus.textContent = error.message;
    } finally {
        fields.disabled = false;
    }
};

function option(value, label) {
    return new Option(label, value);
}

function renderGroupOptions(selected = group.value) {
    const groups = state.get("permissions").value.groups;
    group.replaceChildren(option("", "全局默认"));
    for (const [id, item] of Object.entries(groups)) {
        group.add(option(id, item.label ? item.label + " · " + id : "群 " + id));
    }
    group.value = Object.hasOwn(groups, selected) ? selected : "";
}

function renderPermissions() {
    const {global, groups} = state.get("permissions").value;
    const overrides = group.value ? groups[group.value].overrides : null;
    table.replaceChildren();
    for (const category of catalog.categories) {
        const capabilities = catalog.capabilities.filter(
            cap => cap.category === category.id && (!overrides || !cap.dm_admin_only)
        );
        if (!capabilities.length) continue;
        const header = table.insertRow();
        header.className = "category";
        const title = document.createElement("th");
        title.colSpan = 5;
        const catLabel = document.createElement("span");
        catLabel.className = "cat-label";
        catLabel.textContent = category.title;
        title.append(catLabel);
        header.append(title);
        for (const cap of capabilities) {
            const row = table.insertRow();
            const name = row.insertCell();
            name.textContent = cap.label;
            name.title = cap.desc;
            const defaults = global[cap.id];
            const roleNames = {enabled: "启用", admin: "管理员", member: "普通用户", autonomous: "机器人自主"};
            for (const key of ["enabled", ...roles]) {
                const cell = row.insertCell();
                cell.dataset.role = roleNames[key];
                const locked = Object.hasOwn(cap.role_locks, key);
                const inherited = key === "enabled" ? defaults.enabled : defaults.roles[key];
                const label = cap.label + "：" + roleNames[key];
                if (locked) {
                    const badge = document.createElement("span");
                    badge.className = "perm-lock";
                    badge.textContent = cap.role_locks[key] ? "固定允许" : "固定禁止";
                    cell.append(badge);
                } else if (!overrides) {
                    const input = document.createElement("input");
                    input.type = "checkbox";
                    input.checked = inherited;
                    input.setAttribute("aria-label", label);
                    input.onchange = () => {
                        if (key === "enabled") defaults.enabled = input.checked;
                        else defaults.roles[key] = input.checked;
                    };
                    cell.append(input);
                } else {
                    const select = document.createElement("select");
                    select.add(option("", "继承：" + (inherited ? "开" : "关")));
                    select.add(option("true", "开启"));
                    select.add(option("false", "关闭"));
                    const current = overrides[cap.id];
                    select.value = String((key === "enabled" ? current?.enabled : current?.roles?.[key]) ?? "");
                    select.setAttribute("aria-label", label);
                    select.onchange = () => {
                        const entry = overrides[cap.id] ??= {};
                        const target = key === "enabled" ? entry : (entry.roles ??= {});
                        if (select.value) target[key] = select.value === "true";
                        else delete target[key];
                        if (entry.roles && !Object.keys(entry.roles).length) delete entry.roles;
                        if (!Object.keys(entry).length) delete overrides[cap.id];
                    };
                    cell.append(select);
                }
            }
        }
    }
}

function fieldsFor(section) {
    return document.getElementById(section).querySelector(":scope > fieldset");
}

function settingsFieldsets(section) {
    return section === "group_chat" ? groupSettings : [fieldsFor(section)];
}

function groupSetting(key) {
    return groupSettings.find(fields => fields.elements.namedItem(key)).elements.namedItem(key);
}

function renderRateGroups(selected = rateGroup.value) {
    const {groups} = state.get("group_rates").value;
    const allowed = state.get("scope").value.GROUP_WHITELIST_IDS.split(",").filter(Boolean);
    const ids = [...new Set([...allowed, ...Object.keys(groups)])];
    rateGroup.replaceChildren(option("", "选择群号"), ...ids.map(id => option(
        id, "群 " + id + (Object.keys(groups[id] ?? {}).length ? " · 已覆盖" : "")
    )));
    rateGroup.value = ids.includes(selected) ? selected : "";
    renderRateFields();
}

function renderRateFields() {
    rateFields.replaceChildren();
    rateMediaFields.replaceChildren();
    clearRates.disabled = !rateGroup.value;
    if (!rateGroup.value) return;
    const {groups, fields} = state.get("group_rates").value;
    const overrides = groups[rateGroup.value] ??= {};
    const defaults = state.get("group_chat").value;
    for (const key of fields) {
        const source = groupSetting(key);
        const label = document.createElement("label");
        label.textContent = source.parentElement.textContent.trim();
        let control;
        if (source.type === "checkbox") {
            control = document.createElement("select");
            control.add(option("", "继承：" + (defaults[key] ? "开" : "关")));
            control.add(option("true", "开"));
            control.add(option("false", "关"));
        } else {
            control = source.cloneNode();
            control.required = false;
            control.placeholder = "继承：" + defaults[key];
        }
        control.value = overrides[key] ?? "";
        control.oninput = () => {
            if (control.value === "" && !control.validity.badInput) {
                delete overrides[key];
            } else {
                overrides[key] = control.type === "number" ? control.valueAsNumber : control.value === "true";
            }
        };
        label.append(control);
        const target = source.closest("#ambient-media-defaults") ? rateMediaFields : rateFields;
        target.append(label);
    }
}

rateGroup.onchange = renderRateFields;
document.querySelector("#add-rate-group").onclick = () => {
    const id = rateGroupId.value.trim();
    if (!/^[0-9]{5,15}$/.test(id)) {
        announce("请输入 5–15 位群号。", true);
        return;
    }
    state.get("group_rates").value.groups[id] ??= {};
    renderRateGroups(id);
    rateGroupId.value = "";
};
clearRates.onclick = () => {
    state.get("group_rates").value.groups[rateGroup.value] = {};
    renderRateGroups();
};

const pokeRateAccount = document.querySelector("#poke-rate-account");
const pokeRateId = document.querySelector("#new-poke-rate-account");
const pokeRateFields = document.querySelector("#poke-rate-fields");
const clearPokeRates = document.querySelector("#clear-poke-rate-account");
const pokeRateInputs = Array.from(pokeRateFields.querySelectorAll("input"));

function renderPokeRateFields() {
    const uid = pokeRateAccount.value;
    pokeRateFields.hidden = !uid;
    clearPokeRates.disabled = !uid;
    if (!uid) return;
    const accounts = state.get("poke_rates").value;
    const overrides = accounts[uid];
    for (const input of pokeRateInputs) {
        input.placeholder = input.dataset.inherit || ("继承：" + state.get("group_chat").value[input.name]);
        input.value = overrides[input.name] ?? "";
        input.oninput = () => {
            if (input.value === "" && !input.validity.badInput) delete overrides[input.name];
            else overrides[input.name] = input.valueAsNumber;
        };
    }
}

function renderPokeRateAccounts(selected = pokeRateAccount.value) {
    const ids = Object.keys(state.get("poke_rates").value);
    pokeRateAccount.replaceChildren(option("", "选择 QQ 号"), ...ids.map(id => option(id, id)));
    pokeRateAccount.value = ids.includes(selected) ? selected : "";
    renderPokeRateFields();
}

pokeRateAccount.onchange = renderPokeRateFields;
document.querySelector("#add-poke-rate-account").onclick = () => {
    const uid = pokeRateId.value.trim();
    if (!/^[0-9]{5,15}$/.test(uid)) {
        announce("请输入 5–15 位 QQ 号。", true);
        return;
    }
    state.get("poke_rates").value[uid] ??= {};
    renderPokeRateAccounts(uid);
    pokeRateId.value = "";
};
clearPokeRates.onclick = () => {
    delete state.get("poke_rates").value[pokeRateAccount.value];
    renderPokeRateAccounts();
};

const qqStatsHours = document.querySelector("#qq-stats-hours");
const qqStatsFilter = document.querySelector("#qq-stats-filter");
const qqStatsSummary = document.querySelector("#qq-stats-summary");
const qqStatsRows = document.querySelector("#qq-stats-rows");
const qqStatsRefresh = document.querySelector("#refresh-qq-stats");
let qqStatsData = [];

function renderQQStats() {
    const filter = qqStatsFilter.value.trim();
    const rows = qqStatsData.filter(row => row.sender_id.includes(filter));
    renderRows(qqStatsRows, rows.map(row => [
        row.sender_id, ...["total", "wakeups", "direct", "ambient", "dm", "poke", "light_poke"]
            .map(key => usageNumber.format(row[key])),
    ]));
    for (const [i, row] of rows.entries()) {
        const button = document.createElement("button");
        button.type = "button";
        button.textContent = "管理";
        button.setAttribute("aria-label", "管理 QQ " + row.sender_id);
        button.onclick = () => {
            state.get("poke_rates").value[row.sender_id] ??= {};
            renderPokeRateAccounts(row.sender_id);
            document.getElementById("qq-rate-settings").scrollIntoView({block: "start"});
            pokeRateAccount.focus({preventScroll: true});
        };
        qqStatsRows.rows[i].insertCell().append(button);
    }
    qqStatsSummary.textContent = rows.length
        ? "显示 " + usageNumber.format(rows.length) + " 个 QQ 号 · 共 "
            + usageNumber.format(rows.reduce((sum, row) => sum + row.total, 0)) + " 次互动"
        : (filter ? "没有匹配的 QQ 号。" : "这个时间范围内还没有逐号记录。");
}

async function loadQQStats() {
    qqStatsRefresh.disabled = true;
    qqStatsHours.disabled = true;
    qqStatsFilter.disabled = true;
    qqStatsRows.replaceChildren();
    qqStatsSummary.textContent = "正在读取互动统计…";
    try {
        const {value} = await request("/api/qq-interactions?hours=" + qqStatsHours.value);
        qqStatsData = value;
        renderQQStats();
    } catch (error) {
        qqStatsData = [];
        qqStatsSummary.textContent = error.message;
    } finally {
        qqStatsRefresh.disabled = false;
        qqStatsHours.disabled = false;
        qqStatsFilter.disabled = false;
    }
}

qqStatsHours.onchange = loadQQStats;
qqStatsFilter.oninput = renderQQStats;
qqStatsRefresh.onclick = loadQQStats;

function render(section, savedFields) {
    const {value} = state.get(section);
    if (section === "persona") {
        document.querySelector("#prompt").value = value;
    } else if (section === "permissions") {
        renderGroupOptions();
        renderPermissions();
    } else if (section === "group_rates") {
        renderRateGroups();
    } else if (section === "poke_rates") {
        renderPokeRateAccounts();
        if (!document.querySelector("#poke_rates").hidden && !qqStatsRefresh.disabled) loadQQStats();
    } else {
        const fieldsets = savedFields ? [savedFields] : settingsFieldsets(section);
        for (const fields of fieldsets) {
            for (const field of fields.querySelectorAll("[name]")) {
                const item = value[field.name];
                if (field.type === "checkbox") field.checked = item;
                else field.value = item;
            }
        }
    }
    settingsFieldsets(section).forEach(fields => { fields.disabled = false; });
}

function payload(section, fieldset) {
    if (section === "poke_rates") {
        if (pokeRateAccount.value && !pokeRateInputs.every(input => input.reportValidity())) return null;
        return state.get(section).value;
    }
    if (section === "persona") return document.querySelector("#prompt").value;
    if (section === "group_rates") {
        const inputs = [...fieldsFor("group_rates").querySelectorAll("#rate-fields :is(input,select), #rate-media-fields :is(input,select)")];
        if (!inputs.every(input => input.reportValidity())) return null;
        return state.get(section).value.groups;
    }
    if (section === "permissions") {
        const {global, groups} = state.get(section).value;
        return {global, groups: Object.fromEntries(
            Object.entries(groups).filter(([, item]) => item.label || Object.keys(item.overrides).length)
        )};
    }
    const fields = [...fieldset.querySelectorAll("[name]")];
    if (!fields.every(field => field.reportValidity())) return null;
    const values = Object.fromEntries(fields.map(field => [field.name,
        field.type === "checkbox" ? field.checked :
        field.type === "number" ? field.valueAsNumber : field.value
    ]));
    return section === "group_chat" ? {...state.get(section).value, ...values} : values;
}

const stickerScope = document.querySelector("#sticker-scope");
const stickerFilter = document.querySelector("#sticker-filter");
const stickerGrid = document.querySelector("#sticker-grid");
const stickerEmpty = document.querySelector("#sticker-empty");
const stickerSummary = document.querySelector("#sticker-summary");
const refreshStickers = document.querySelector("#refresh-stickers");
let stickersData = [];

function formatStickerScope(scope) {
    if (scope === "global") return "全局";
    if (scope.startsWith("g:")) return "群 " + scope.slice(2);
    if (scope.startsWith("dm:")) return "私聊 " + scope.slice(3);
    return scope;
}

function formatBytes(bytes) {
    if (!Number.isFinite(bytes) || bytes <= 0) return "";
    if (bytes < 1024) return bytes + " B";
    if (bytes < 1024 * 1024) return (bytes / 1024).toFixed(1) + " KB";
    return (bytes / (1024 * 1024)).toFixed(2) + " MB";
}

function renderStickerScopes() {
    if (!stickerScope) return;
    const prev = stickerScope.value || "all";
    const scopes = [...new Set(stickersData.map(s => s.scope))];
    scopes.sort((a, b) => (a === "global" ? -1 : b === "global" ? 1 : a.localeCompare(b)));
    stickerScope.replaceChildren(
        option("all", "全部库（" + stickersData.length + "）"),
        ...scopes.map(sc => {
            const cnt = stickersData.filter(s => s.scope === sc).length;
            return option(sc, formatStickerScope(sc) + "（" + cnt + "）");
        }),
    );
    stickerScope.value = prev === "all" || scopes.includes(prev) ? prev : "all";
}

function renderStickers() {
    if (!stickerGrid) return;
    const scopeVal = stickerScope?.value || "all";
    const query = (stickerFilter?.value || "").trim().toLowerCase();
    const list = stickersData.filter(item =>
        (scopeVal === "all" || item.scope === scopeVal) &&
        (
            !query ||
            item.name.toLowerCase().includes(query) ||
            item.scope.toLowerCase().includes(query) ||
            (item.tags || "").toLowerCase().includes(query) ||
            (item.description || "").toLowerCase().includes(query)
        )
    );
    const totalSize = list.reduce((sum, s) => sum + (s.size || 0), 0);
    stickerSummary.textContent = stickersData.length
        ? "显示 " + list.length + " / " + stickersData.length + " 个表情"
            + (totalSize ? " · 共 " + formatBytes(totalSize) : "")
        : "还没有收藏的表情。";
    stickerGrid.replaceChildren();
    if (stickerEmpty) {
        stickerEmpty.hidden = list.length > 0;
        stickerEmpty.textContent = stickersData.length ? "没有匹配的表情。" : "还没有收藏的表情。";
    }
    for (const item of list) {
        const card = document.createElement("div");
        card.className = "sticker-card";

        const thumb = document.createElement("div");
        thumb.className = "sticker-thumb";
        const img = document.createElement("img");
        img.src = "/api/media/stickers/" + item.id;
        img.alt = item.name;
        img.loading = "lazy";
        const badge = document.createElement("span");
        badge.className = "sticker-badge" + (item.scope === "global" ? " is-global" : "");
        badge.textContent = formatStickerScope(item.scope);
        thumb.append(img, badge);

        const meta = document.createElement("div");
        meta.className = "sticker-meta";
        const nameEl = document.createElement("div");
        nameEl.className = "sticker-name";
        nameEl.textContent = item.name;
        nameEl.title = item.name;
        const subEl = document.createElement("div");
        subEl.className = "sticker-sub";
        const subParts = [item.format, formatBytes(item.size)];
        if (item.use_count) subParts.push("用过 " + item.use_count + " 次");
        subEl.textContent = subParts.filter(Boolean).join(" · ");
        meta.append(nameEl, subEl);
        const tagList = (item.tags || "").split(/[,，、\s]+/).map(t => t.trim()).filter(Boolean);
        if (tagList.length) {
            const tagsEl = document.createElement("div");
            tagsEl.className = "sticker-tags";
            for (const tg of tagList.slice(0, 4)) {
                const chip = document.createElement("span");
                chip.className = "sticker-tag";
                chip.textContent = "#" + tg;
                tagsEl.append(chip);
            }
            meta.append(tagsEl);
        }
        if (item.description && item.description !== item.name) {
            const descEl = document.createElement("div");
            descEl.className = "sticker-desc";
            descEl.textContent = item.description;
            descEl.title = item.description;
            meta.append(descEl);
        }

        const actions = document.createElement("div");
        actions.className = "sticker-card-actions";
        const renameBtn = document.createElement("button");
        renameBtn.type = "button";
        renameBtn.textContent = "编辑";
        const delBtn = document.createElement("button");
        delBtn.type = "button";
        delBtn.className = "danger";
        delBtn.textContent = "删除";

        let confirmTimer = null;
        delBtn.onclick = async () => {
            if (!delBtn.classList.contains("confirming")) {
                delBtn.classList.add("confirming");
                delBtn.textContent = "确认删？";
                confirmTimer = window.setTimeout(() => {
                    delBtn.classList.remove("confirming");
                    delBtn.textContent = "删除";
                }, 3500);
                return;
            }
            window.clearTimeout(confirmTimer);
            delBtn.disabled = true;
            renameBtn.disabled = true;
            try {
                await request("/api/media/stickers/" + item.id + "/delete", {
                    method: "POST",
                    headers: {"Content-Type": "application/json"},
                    body: "{}",
                });
                stickersData = stickersData.filter(s => s.id !== item.id);
                renderStickerScopes();
                renderStickers();
                announce("已删除表情「" + item.name + "」。");
            } catch (error) {
                announce(error.message, true);
                delBtn.disabled = false;
                renameBtn.disabled = false;
                delBtn.classList.remove("confirming");
                delBtn.textContent = "删除";
            }
        };

        renameBtn.onclick = () => {
            const form = document.createElement("form");
            form.className = "sticker-edit-form";
            const input = document.createElement("input");
            input.type = "text";
            input.value = item.name;
            input.maxLength = 32;
            input.required = true;
            input.placeholder = "名称";
            input.setAttribute("aria-label", "备注名称");
            const tagsInput = document.createElement("input");
            tagsInput.type = "text";
            tagsInput.value = item.tags || "";
            tagsInput.maxLength = 80;
            tagsInput.placeholder = "标签（逗号分隔，如 震惊,猫猫）";
            tagsInput.setAttribute("aria-label", "表情标签");
            const descInput = document.createElement("input");
            descInput.type = "text";
            descInput.value = item.description || "";
            descInput.maxLength = 120;
            descInput.placeholder = "使用场景或画面说明";
            descInput.setAttribute("aria-label", "画面描述");
            const row = document.createElement("div");
            row.className = "sticker-card-actions";
            row.style.padding = "0";
            const saveBtn = document.createElement("button");
            saveBtn.type = "submit";
            saveBtn.className = "primary";
            saveBtn.textContent = "保存";
            const cancelBtn = document.createElement("button");
            cancelBtn.type = "button";
            cancelBtn.textContent = "取消";
            row.append(saveBtn, cancelBtn);
            form.append(input, tagsInput, descInput, row);

            const restore = () => {
                form.replaceWith(meta, actions);
            };
            cancelBtn.onclick = restore;
            form.onsubmit = async event => {
                event.preventDefault();
                const nextName = input.value.trim();
                const nextTags = tagsInput.value.trim();
                const nextDesc = descInput.value.trim();
                if (!nextName) {
                    restore();
                    return;
                }
                if (
                    nextName === item.name &&
                    nextTags === (item.tags || "") &&
                    nextDesc === (item.description || "")
                ) {
                    restore();
                    return;
                }
                saveBtn.disabled = true;
                cancelBtn.disabled = true;
                input.disabled = true;
                tagsInput.disabled = true;
                descInput.disabled = true;
                try {
                    const {value: updated} = await request("/api/media/stickers/" + item.id + "/update", {
                        method: "POST",
                        headers: {"Content-Type": "application/json"},
                        body: JSON.stringify({name: nextName, tags: nextTags, description: nextDesc}),
                    });
                    item.name = updated.name;
                    item.tags = updated.tags || "";
                    item.description = updated.description || "";
                    renderStickers();
                    announce("已更新表情「" + updated.name + "」。");
                } catch (error) {
                    announce(error.message, true);
                    saveBtn.disabled = false;
                    cancelBtn.disabled = false;
                    input.disabled = false;
                    tagsInput.disabled = false;
                    descInput.disabled = false;
                    input.focus();
                }
            };
            meta.replaceWith(form);
            actions.remove();
            input.focus();
            input.select();
        };

        actions.append(renameBtn, delBtn);
        card.append(thumb, meta, actions);
        stickerGrid.append(card);
    }
}

async function loadStickers() {
    refreshStickers.disabled = true;
    try {
        const {value} = await request("/api/media/stickers");
        stickersData = value;
        renderStickerScopes();
        renderStickers();
    } catch (error) {
        announce(error.message, true);
    } finally {
        refreshStickers.disabled = false;
    }
}

if (stickerScope) stickerScope.onchange = renderStickers;
if (stickerFilter) stickerFilter.oninput = renderStickers;
refreshStickers.onclick = loadStickers;

const imgpoolSummary = document.querySelector("#imgpool-summary");
const imgpoolList = document.querySelector("#imgpool-list");
const imgpoolEmpty = document.querySelector("#imgpool-empty");
const refreshImgpool = document.querySelector("#refresh-imgpool");
const imgpoolForm = document.querySelector("#imgpool-import-form");
const imgpoolName = document.querySelector("#imgpool-name");
const imgpoolCred = document.querySelector("#imgpool-cred");
const imgpoolImportBtn = document.querySelector("#imgpool-import-btn");
const charrefBox = document.querySelector("#charref-box");
const charrefStrip = document.querySelector("#charref-strip");
const CHARREF_LABELS = {
    front: "正面",
    side: "侧面",
    back: "背面",
    turnaround: "三视图",
    expressions: "表情差分",
    details: "眼耳发饰",
    costume: "服饰拆分",
    palette: "配色星芒",
    sheet_full: "完整原图",
};

function renderImageGenPool(info) {
    if (!imgpoolList || !info) return;
    const lim = info.limits || {};
    const statusParts = [
        info.enabled === false ? "总开关：已关闭" : "总开关：已开启",
        "可用账号 " + (info.ready_count || 0) + " / " + (info.total_accounts || 0),
        "今日已画 " + (info.today_total || 0) + " 张",
    ];
    if (info.inflight) statusParts.push("绘制中 " + info.inflight);
    statusParts.push("限额：群友 " + (lim.user_daily_limit ?? 3) + "/日 · 单群 " + (lim.group_daily_limit ?? 20) + "/日 · 自主 " + (lim.auto_daily_limit ?? 2) + "/日");
    if (!info.codex_installed) statusParts.unshift("⚠ 未检测到 codex CLI");
    if (imgpoolSummary) imgpoolSummary.textContent = statusParts.join(" · ");

    const accounts = info.accounts || [];
    imgpoolList.replaceChildren();
    if (imgpoolEmpty) imgpoolEmpty.hidden = accounts.length > 0;
    for (const acc of accounts) {
        const row = document.createElement("div");
        row.className = "imgpool-row";

        const left = document.createElement("div");
        left.className = "imgpool-info";
        const title = document.createElement("div");
        title.className = "imgpool-title";
        const nameSpan = document.createElement("span");
        nameSpan.textContent = acc.name + (acc.email_hint ? " (" + acc.email_hint + ")" : "");
        const pill = document.createElement("span");
        pill.className = "imgpool-pill " + (
            acc.status === "ready" ? "is-ready"
            : acc.status === "cooldown" ? "is-cooldown"
            : "is-off"
        );
        pill.textContent = acc.status === "ready"
            ? "就绪"
            : acc.status === "cooldown"
            ? "冷却 " + Math.ceil((acc.cooldown_remaining || 0) / 60) + " 分"
            : acc.status === "disabled"
            ? "已停用"
            : "未登录";
        title.append(nameSpan, pill);

        const meta = document.createElement("div");
        meta.className = "imgpool-meta";
        const mParts = ["今日 " + (acc.today_count || 0) + " 张", "累计 " + (acc.total_count || 0) + " 张"];
        if (acc.last_error) mParts.push("最近异常：" + acc.last_error.slice(0, 60));
        meta.textContent = mParts.join(" · ");
        left.append(title, meta);

        const acts = document.createElement("div");
        acts.className = "imgpool-actions";
        const toggleBtn = document.createElement("button");
        toggleBtn.type = "button";
        toggleBtn.textContent = acc.enabled ? (acc.status === "cooldown" ? "重置冷却" : "停用") : "启用";
        toggleBtn.onclick = async () => {
            toggleBtn.disabled = true;
            try {
                const nextEnabled = acc.status === "cooldown" ? true : !acc.enabled;
                await request("/api/image-gen/accounts/" + encodeURIComponent(acc.name) + "/toggle", {
                    method: "POST",
                    headers: {"Content-Type": "application/json"},
                    body: JSON.stringify({enabled: nextEnabled}),
                });
                await loadImageGenPool();
                announce("已更新绘图账号「" + acc.name + "」状态。");
            } catch (error) {
                announce(error.message, true);
                toggleBtn.disabled = false;
            }
        };

        const delBtn = document.createElement("button");
        delBtn.type = "button";
        delBtn.className = "danger";
        delBtn.textContent = "删除";
        let delTimer = null;
        delBtn.onclick = async () => {
            if (!delBtn.classList.contains("confirming")) {
                delBtn.classList.add("confirming");
                delBtn.textContent = "确认删？";
                delTimer = window.setTimeout(() => {
                    delBtn.classList.remove("confirming");
                    delBtn.textContent = "删除";
                }, 3500);
                return;
            }
            window.clearTimeout(delTimer);
            delBtn.disabled = true;
            try {
                await request("/api/image-gen/accounts/" + encodeURIComponent(acc.name) + "/delete", {
                    method: "POST",
                    headers: {"Content-Type": "application/json"},
                    body: "{}",
                });
                await loadImageGenPool();
                announce("已删除绘图账号「" + acc.name + "」。");
            } catch (error) {
                announce(error.message, true);
                delBtn.disabled = false;
            }
        };
        acts.append(toggleBtn, delBtn);
        row.append(left, acts);
        imgpoolList.append(row);
    }

    const refs = info.char_refs || [];
    if (charrefBox && charrefStrip) {
        charrefBox.hidden = refs.length === 0;
        charrefStrip.replaceChildren();
        for (const rf of refs) {
            const card = document.createElement("div");
            card.className = "charref-card";
            const img = document.createElement("img");
            img.src = "/api/image-gen/refs/" + encodeURIComponent(rf.id);
            img.alt = rf.id;
            img.loading = "lazy";
            const lbl = document.createElement("span");
            lbl.textContent = (CHARREF_LABELS[rf.id] || rf.id) + " (" + rf.id + ")";
            card.append(img, lbl);
            charrefStrip.append(card);
        }
    }
}

async function loadImageGenPool() {
    if (!refreshImgpool) return;
    refreshImgpool.disabled = true;
    try {
        const {value} = await request("/api/image-gen/accounts");
        renderImageGenPool(value);
    } catch (error) {
        if (imgpoolSummary) imgpoolSummary.textContent = "加载失败：" + error.message;
    } finally {
        refreshImgpool.disabled = false;
    }
}

if (refreshImgpool) refreshImgpool.onclick = loadImageGenPool;
if (imgpoolForm) {
    imgpoolForm.onsubmit = async event => {
        event.preventDefault();
        const name = (imgpoolName?.value || "").trim();
        const credential = (imgpoolCred?.value || "").trim();
        if (!name || !credential) return;
        imgpoolImportBtn.disabled = true;
        try {
            const {value} = await request("/api/image-gen/accounts/import", {
                method: "POST",
                headers: {"Content-Type": "application/json"},
                body: JSON.stringify({name, credential}),
            });
            imgpoolName.value = "";
            imgpoolCred.value = "";
            await loadImageGenPool();
            announce(
                "已导入账号「" + value.name + "」"
                + (value.logged_in ? "，登录态校验通过！" : "（提示：" + (value.status_msg || "待校验") + "）"),
                !value.logged_in
            );
        } catch (error) {
            announce(error.message, true);
        } finally {
            imgpoolImportBtn.disabled = false;
        }
    };
}

const refreshUsage = document.querySelector("#refresh-usage");
const refreshQuota = document.querySelector("#refresh-quota");
const agyAccount = document.querySelector("#agy-account");
const agyQuotas = document.querySelector("#agy-quotas");
const agyQuotaModels = document.querySelector("#agy-quota-models");
const usageSummary = document.querySelector("#hakimi-usage-summary");
const usageModels = document.querySelector("#hakimi-usage-models");
const modelRangeForm = document.querySelector("#hakimi-model-range");
const modelRangeFields = modelRangeForm.querySelector("fieldset");
const modelRangeStart = document.querySelector("#hakimi-range-start");
const modelRangeEnd = document.querySelector("#hakimi-range-end");
let selectedModelRange = null;
const wakeupRows = document.querySelector("#hakimi-wakeups");
const wakeupReasons = [
    ["poke", "戳一戳"], ["mention_reply", "@ / 引用回复"], ["name_keyword", "点名 / 关键词"],
    ["ambient", "主动插话（抽签）"], ["dm", "私聊消息"],
];
const wakeupWindows = ["last_hour", "last_24h", "today", "last_30_days"];
const callSummary = document.querySelector("#hakimi-call-summary");
const callRows = document.querySelector("#hakimi-call-rows");
const callPeriod = document.querySelector("#hakimi-call-period");
const callWindow = document.querySelector("#hakimi-call-window");
const callTokens = document.querySelector("#hakimi-call-tokens");
let callUsage;
const callChart = document.querySelector("#hakimi-call-chart");
const callBars = document.querySelector("#hakimi-hourly-bars");
const callSelection = document.querySelector("#hakimi-call-selection");
const quotaGroups = [["gemini", "Gemini", /^Gemini /], ["3p", "Claude / GPT", /^(Claude|GPT)[ -]/]];
const quotaWindows = [["5h", "5 小时"], ["weekly", "每周"]];
const resetTime = new Intl.DateTimeFormat("zh-CN", {
    dateStyle: "medium", timeStyle: "medium", timeZone: "Asia/Shanghai",
});
const usageNumber = new Intl.NumberFormat("zh-CN");
const rateNumber = new Intl.NumberFormat("zh-CN", {maximumFractionDigits: 1});
const callTime = new Intl.DateTimeFormat("zh-CN", {
    month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit",
    timeZone: "Asia/Shanghai", hourCycle: "h23",
});
const callClock = new Intl.DateTimeFormat("zh-CN", {
    hour: "2-digit", minute: "2-digit", timeZone: "Asia/Shanghai", hourCycle: "h23",
});
const callDay = new Intl.DateTimeFormat("zh-CN", {
    month: "numeric", day: "numeric", timeZone: "Asia/Shanghai",
});
const apiCost = new Intl.NumberFormat("en-US", {style: "currency", currency: "USD"});
const quotaPercent = new Intl.NumberFormat("zh-CN", {style: "percent", maximumFractionDigits: 2});

function renderRows(table, rows) {
    table.replaceChildren();
    for (const values of rows) {
        const row = table.insertRow();
        for (const value of values) row.insertCell().textContent = value;
    }
}

function renderQuotas(quota) {
    renderRows(agyQuotas, quotaGroups.flatMap(([group, label]) => quotaWindows.map(([window, cycle]) => {
        const entry = quota[group + "-" + window];
        let remaining = "官方数据不可用";
        if (entry?.disabled) remaining = "官方标记为停用";
        else if (Number.isFinite(entry?.remaining_fraction)) remaining = quotaPercent.format(entry.remaining_fraction);
        else if (Number.isFinite(entry?.remaining_amount)) remaining = usageNumber.format(entry.remaining_amount);
        const reset = Date.parse(entry?.reset_time);
        return [label, cycle, remaining, Number.isFinite(reset) ? resetTime.format(reset) : "官方数据不可用"];
    })));
}

function callInterval(row) {
    return callTime.format(row.start * 1000) + "–" + callTime.format(row.end * 1000);
}

function renderCallChart(rows, peak, daily) {
    const ns = "http://www.w3.org/2000/svg";
    function mark(parent, name, attrs, label) {
        const node = document.createElementNS(ns, name);
        for (const [key, value] of Object.entries(attrs)) node.setAttribute(key, value);
        if (label !== undefined) node.textContent = label;
        parent.append(node);
        return node;
    }
    callBars.replaceChildren();
    const left = 48, bottom = 192, height = 158, slot = 648 / rows.length;
    const width = slot * .7;
    const unit = peak < 20 ? 1 : peak < 200 ? 5 : 50;
    callBars.setAttribute("aria-label", daily
        ? "最近 30 天每日模型调用堆叠柱状图（北京时间）"
        : "最近 24 小时逐小时模型调用堆叠柱状图（北京时间）");
    const step = Math.max(unit, Math.ceil(peak / (4 * unit)) * unit);
    const scale = height / (4 * step);
    const grid = mark(callBars, "g", {class: "call-grid", "aria-hidden": "true"});
    mark(grid, "text", {x: 5, y: 18}, "次数");
    for (let i = 0; i <= 4; i++) {
        const y = bottom - i * height / 4;
        mark(grid, "line", {x1: left, y1: y, x2: left + rows.length * slot, y2: y});
        mark(grid, "text", {x: left - 7, y: y + 4, "text-anchor": "end"}, i * step);
    }
    let selected;
    [...rows].reverse().forEach((row, i) => {
        const x = left + i * slot + (slot - width) / 2;
        const label = (daily ? callDay.format(row.start * 1000) : callInterval(row))
            + "：共 " + usageNumber.format(row.total) + " 次（聊天 " + usageNumber.format(row.chat)
            + "，后台记忆 " + usageNumber.format(row.memory) + "）"
            + (daily ? "，" + usageNumber.format(row.tokens) + " Token" : "");
        const bar = mark(callBars, "g", {
            class: "call-bar", tabindex: "0", role: "button", "aria-label": label,
        });
        mark(bar, "title", {}, label);
        mark(bar, "rect", {x, y: bottom - row.chat * scale, width, height: row.chat * scale, class: "call-chat"});
        mark(bar, "rect", {x, y: bottom - row.total * scale, width, height: row.memory * scale, class: "call-memory"});
        mark(bar, "rect", {x: x - 2, y: bottom - Math.max(row.total * scale, 12),
            width: width + 4, height: Math.max(row.total * scale, 12), class: "call-hit"});
        function select() {
            if (selected) selected.removeAttribute("data-selected");
            selected = bar;
            bar.setAttribute("data-selected", "");
            callSelection.textContent = label;
        }
        bar.addEventListener("click", select);
        bar.addEventListener("focus", select);
        bar.addEventListener("keydown", event => {
            if (event.key === "Enter" || event.key === " ") {
                event.preventDefault();
                select();
            }
        });
        if (daily ? i % 5 === 4 : i % 4 === 3) {
            const tick = daily ? callDay.format(row.start * 1000) : callClock.format(row.end * 1000);
            mark(grid, "text", {x: x + width / 2, y: 214, "text-anchor": "middle"}, tick);
        }
        if (row === rows[0]) select();
    });
    callChart.hidden = false;
}

function renderCalls() {
    const daily = callPeriod.value === "daily";
    const rows = callUsage[callPeriod.value];
    const latest = rows[0];
    callTokens.hidden = !daily;
    callWindow.textContent = daily
        ? "按北京时间自然日统计，今天尚未结束。"
        : "按刷新时刻向前每小时分段，时间为北京时间。";
    const totals = rows.reduce((sum, row) => ({
        chat: sum.chat + row.chat, memory: sum.memory + row.memory, total: sum.total + row.total,
    }), {chat: 0, memory: 0, total: 0});
    const counts = rows.map(row => row.total).sort((a, b) => a - b);
    const middle = counts.length / 2;
    const median = (counts[middle - 1] + counts[middle]) / 2;
    callSummary.textContent = (daily ? "今天 " : "最近 1 小时 ") + usageNumber.format(latest.total)
        + " 次（聊天 " + usageNumber.format(latest.chat) + "，后台记忆 " + usageNumber.format(latest.memory)
        + (daily ? "）；最近 30 天 " : "）；最近 24 小时 ") + usageNumber.format(totals.total) + " 次（聊天 "
        + usageNumber.format(totals.chat) + "，后台记忆 " + usageNumber.format(totals.memory)
        + "），平均 " + rateNumber.format(totals.total / rows.length) + (daily ? " 次/天" : " 次/小时")
        + "，中位数 " + rateNumber.format(median) + "，最高 " + usageNumber.format(counts.at(-1)) + " 次。";
    renderCallChart(rows, counts.at(-1), daily);
    renderRows(callRows, rows.map(row => [
        daily ? callDay.format(row.start * 1000) : callInterval(row),
        usageNumber.format(row.chat), usageNumber.format(row.memory), usageNumber.format(row.total),
        ...(daily ? [usageNumber.format(row.tokens)] : []),
    ]));
}

callPeriod.onchange = renderCalls;

function renderWakeups(wakeups) {
    const totals = wakeupWindows.map(window =>
        wakeupReasons.reduce((sum, [key]) => sum + (wakeups[key]?.[window] ?? 0), 0)
    );
    const rows = wakeupReasons.map(([key, label]) => [
        label, ...wakeupWindows.map(window => usageNumber.format(wakeups[key]?.[window] ?? 0)),
    ]);
    renderRows(wakeupRows, [...rows, ["合计", ...totals.map(value => usageNumber.format(value))]]);
}

function renderModelUsage(models, label) {
    const totals = models.reduce((sum, row) => ({
        calls: sum.calls + row.calls,
        tokens: sum.tokens + row.total_tokens,
        cost: sum.cost + (row.api_equivalent_usd ?? 0),
        priced: sum.priced + row.priced_calls,
    }), {calls: 0, tokens: 0, cost: 0, priced: 0});
    const price = (amount, priced, calls) => priced
        ? apiCost.format(amount) + (priced < calls ? "（部分记录）" : "") : "未计价";
    usageSummary.textContent = label + "合计：" + usageNumber.format(totals.calls) + " 次调用 · "
        + usageNumber.format(totals.tokens) + " Token · " + price(totals.cost, totals.priced, totals.calls);
    renderRows(usageModels, models.map(row => [
        row.model || "未记录模型", usageNumber.format(row.calls), usageNumber.format(row.total_tokens),
        price(row.api_equivalent_usd, row.priced_calls, row.calls),
    ]));
}

async function readModelUsage(range) {
    if (range === null) {
        const {value} = await request("/api/hakimi-usage");
        renderModelUsage(value.models, "最近 24 小时");
        return;
    }
    const {value} = await request("/api/hakimi-usage/models?" + new URLSearchParams(range));
    renderModelUsage(value, range.start + " 至 " + range.end + " ");
}

async function changeModelRange(range) {
    if (refreshUsage.disabled) return;
    refreshUsage.disabled = true;
    modelRangeFields.disabled = true;
    usageModels.replaceChildren();
    usageSummary.textContent = "正在读取指定范围的模型用量…";
    try {
        await readModelUsage(range);
        selectedModelRange = range;
        if (range === null) modelRangeForm.reset();
    } catch (error) {
        usageSummary.textContent = error.message;
    } finally {
        modelRangeFields.disabled = false;
        refreshUsage.disabled = false;
    }
}

modelRangeForm.onsubmit = event => {
    event.preventDefault();
    changeModelRange({start: modelRangeStart.value, end: modelRangeEnd.value});
};
document.querySelector("#hakimi-range-reset").onclick = () => changeModelRange(null);

async function loadQuota() {
    if (refreshQuota.disabled) return;
    refreshQuota.disabled = true;
    agyAccount.textContent = "正在读取官方账号和额度…";
    agyQuotas.replaceChildren();
    agyQuotaModels.textContent = "";
    await Promise.all([
        request("/api/agy-status").then(({value}) => {
            agyAccount.textContent = value.email ? "当前登录账号：" + value.email : "官方登录账号不可用。";
            renderQuotas(value.quota);
        }).catch(error => {
            agyAccount.textContent = error.message;
            renderQuotas({});
        }),
        request("/api/models").then(({value}) => {
            const labels = quotaGroups.map(([, label, match]) => {
                const models = value.filter(model => match.test(model.label)).map(model => model.label);
                return models.length ? label + "：" + models.join("、") : "";
            }).filter(Boolean);
            const unmapped = value.filter(model => !quotaGroups.some(([, , match]) => match.test(model.label)));
            if (unmapped.length) labels.push(unmapped.map(model => model.label).join("、") + "：官方额度归属不可用");
            agyQuotaModels.textContent = labels.join("；");
        }).catch(() => {
            agyQuotaModels.textContent = "当前模型列表不可用，表格按官方额度组显示。";
        })
    ]);
    refreshQuota.disabled = false;
}

async function loadUsage() {
    if (refreshUsage.disabled) return;
    refreshUsage.disabled = true;
    modelRangeFields.disabled = true;
    usageSummary.textContent = "正在读取 Hakimi 的 Token 账本…";
    wakeupRows.replaceChildren();
    callSummary.textContent = "正在读取模型调用数据…";
    callRows.replaceChildren();
    callWindow.textContent = "";
    callPeriod.disabled = true;
    callChart.hidden = true;

    try {
        const {value} = await request("/api/hakimi-usage");
        const {models, wakeups} = value;
        renderWakeups(wakeups);
        callUsage = value;
        callPeriod.disabled = false;
        renderCalls();
        if (selectedModelRange === null) renderModelUsage(models, "最近 24 小时");
        else await readModelUsage(selectedModelRange).catch(error => { usageSummary.textContent = error.message; });
    } catch (error) {
        usageSummary.textContent = error.message;
        callSummary.textContent = "";
    } finally {
        refreshUsage.disabled = false;
        modelRangeFields.disabled = false;
    }
}

refreshUsage.onclick = loadUsage;
refreshQuota.onclick = loadQuota;

const colorSchemeMeta = document.querySelector('meta[name="color-scheme"]');
const themeToggle = document.querySelector("#theme-toggle");
const darkQuery = window.matchMedia("(prefers-color-scheme: dark)");

function applyStoredScheme() {
    let stored = null;
    try { stored = window.localStorage.getItem("color-scheme"); } catch {}
    if (colorSchemeMeta) {
        colorSchemeMeta.content = stored === "dark" || stored === "light" ? stored : "light dark";
    }
}
applyStoredScheme();
window.addEventListener("storage", event => {
    if (event.key === "color-scheme") applyStoredScheme();
});
if (themeToggle) {
    themeToggle.onclick = () => {
        const currentMeta = colorSchemeMeta?.content;
        const rendered = currentMeta === "dark" || currentMeta === "light"
            ? currentMeta
            : (darkQuery.matches ? "dark" : "light");
        const next = rendered === "dark" ? "light" : "dark";
        const system = darkQuery.matches ? "dark" : "light";
        try {
            if (next === system) window.localStorage.removeItem("color-scheme");
            else window.localStorage.setItem("color-scheme", next);
        } catch {}
        if (colorSchemeMeta) colorSchemeMeta.content = next === system ? "light dark" : next;
    };
}

const sidebarNav = document.querySelector("#sidebar-nav");
const drawerBackdrop = document.querySelector("#drawer-backdrop");
const drawerOpen = document.querySelector("#drawer-open");
const drawerClose = document.querySelector("#drawer-close");
const headerCrumb = document.querySelector("#header-crumb");

function setDrawer(open) {
    if (!sidebarNav) return;
    sidebarNav.classList.toggle("open", open);
    drawerBackdrop?.classList.toggle("open", open);
    drawerOpen?.setAttribute("aria-expanded", String(open));
}

if (drawerOpen) drawerOpen.onclick = () => setDrawer(true);
if (drawerClose) drawerClose.onclick = () => setDrawer(false);
if (drawerBackdrop) drawerBackdrop.onclick = () => setDrawer(false);
document.addEventListener("keydown", event => {
    if (event.key === "Escape" && sidebarNav?.classList.contains("open")) {
        setDrawer(false);
        drawerOpen?.focus();
    }
});

const pageLinks = [...document.querySelectorAll(".sidebar a[data-page]")];
const pages = [...document.querySelectorAll("main > article")];
let currentPage;

function showPage() {
    const target = document.getElementById(window.location.hash.slice(1));
    const page = target?.closest("main > article")?.id || "group_chat";
    const link = pageLinks.find(item => item.hash === "#" + page) || pageLinks[0];
    for (const item of pages) item.hidden = item.id !== page;
    for (const item of pageLinks) {
        if (item === link) item.setAttribute("aria-current", "page");
        else item.removeAttribute("aria-current");
    }
    if (link) {
        document.title = link.textContent + " · Hakimi";
        if (headerCrumb) headerCrumb.textContent = link.textContent;
    }
    setDrawer(false);
    if (currentPage !== page) {
        currentPage = page;
        announce("");
        if (page === "media") {
            loadStickers();
            loadImageGenPool();
        }
        if (page === "usage") loadUsage();
        if (page === "quota") loadQuota();
        if (page === "webproxy" && state.has("webproxy")) refreshWebproxy();
        if (page === "poke_rates" && state.has("poke_rates") && !qqStatsRefresh.disabled) loadQQStats();
    }
    if (target && target.id !== page) {
        window.requestAnimationFrame(() => target.scrollIntoView({block: "start"}));
    } else {
        window.scrollTo(0, 0);
    }
}

window.addEventListener("hashchange", showPage);

group.onchange = renderPermissions;
document.querySelector("#add-group").onclick = () => {
    const id = groupId.value.trim();
    if (!/^[0-9]{5,15}$/.test(id)) {
        announce("请输入 5–15 位群号。", true);
        return;
    }
    state.get("permissions").value.groups[id] ??= {label: "", overrides: {}};
    renderGroupOptions(id);
    renderPermissions();
    groupId.value = "";
};

document.querySelectorAll("[data-save]").forEach(button => {
    button.onclick = async () => {
        const section = button.dataset.save;
        const fields = button.closest("fieldset");
        const value = payload(section, fields);
        if (value === null) return;
        const fieldsets = settingsFieldsets(section);
        fieldsets.forEach(fieldset => { fieldset.disabled = true; });
        try {
            state.set(section, await request("/api/settings/" + section, {
                method: "PUT",
                headers: {"Content-Type": "application/json", "X-Hakimi-Revision": state.get(section).revision},
                body: JSON.stringify(value),
            }));
            render(section, fields);
            if (section === "scope" || section === "group_chat") renderRateGroups();
            if (section === "group_chat") renderPokeRateFields();
            if (section === "media") loadImageGenPool();
            announce(section === "permissions" ? "权限已保存。" :
                section === "poke_rates" ? "逐 QQ 号互动设置已保存并生效。" :
                section === "poke_replies" ? "轻回复池和挑选提示词已保存。" :
                section === "message_filters" ? "消息过滤已保存并生效。" : "已保存。重启 Hakimi 让设置完整生效。");
        } catch (error) {
            announce(error.message, true);
        } finally {
            fieldsets.forEach(fieldset => { fieldset.disabled = false; });
        }
    };
});

const loadModels = document.querySelector("#load-models");
loadModels.onclick = async () => {
    loadModels.disabled = true;
    announce("正在读取 Antigravity 模型…");
    try {
        const {value} = await request("/api/models");
        document.querySelector("#available-models").replaceChildren(
            ...value.map(model => option(model.id, model.label))
        );
        document.querySelector('[name="AGY_MODEL"]').focus();
        announce("已读取 " + value.length + " 个模型。点击模型框选择。");
    } catch (error) {
        announce(error.message, true);
    } finally {
        loadModels.disabled = false;
    }
};

function renderChatPower({value}) {
    chatToggle.setAttribute("aria-checked", value);
    chatToggle.textContent = value ? "聊天：开启" : "聊天：关闭";
}

chatToggle.onclick = async () => {
    chatToggle.disabled = true;
    const {value, revision} = state.get("chat_power");
    try {
        const result = await request(chatPowerEndpoint, {
            method: "PUT",
            headers: {"Content-Type": "application/json", "X-Hakimi-Revision": revision},
            body: JSON.stringify(!value),
        });
        state.set("chat_power", result);
        renderChatPower(result);
        announce(result.value ? "群聊和私聊已恢复。" : "聊天已关闭，只响应功能指令。");
    } catch (error) {
        announce(error.message, true);
    } finally {
        chatToggle.disabled = false;
    }
};

restart.onclick = async () => {
    restart.disabled = true;
    announce("正在重启 Hakimi…");
    try {
        await request("/api/restart", {method: "POST", headers: {"Content-Type": "application/json"}, body: "{}"});
        announce("Hakimi 已重启。");
    } catch (error) {
        announce(error.message, true);
    } finally {
        restart.disabled = false;
    }
};

const webStatus = document.querySelector("#web-status");
const webSlots = document.querySelector("#web-slots");
const webModels = document.querySelector("#web-models");
const webCookie = document.querySelector('[name="web_cookie"]');
const webSaveCookie = document.querySelector("#web-save-cookie");
const webTest = document.querySelector("#web-test");
const webRefresh = document.querySelector("#web-refresh");

function webAnnounce(message, isError = false) {
    webStatus.textContent = message;
    webStatus.dataset.error = isError;
}

async function refreshWebproxy() {
    try {
        const {value} = await request("/api/webproxy/status");
        const exits = (value.proxies || []).map(item => item.name).filter(Boolean).join("、") || "直连";
        const keep = value.keepalive || {};
        const stamp = keep.checked_at
            ? new Date(keep.checked_at * 1000).toLocaleTimeString("zh-CN", {hour: "2-digit", minute: "2-digit"})
            : "";
        const tk = value.takeover || {};
        const tkBox = document.querySelector('[name="WEB_TAKEOVER"]');
        if (tkBox && typeof tk.enabled === "boolean") tkBox.checked = tk.enabled;
        const tkState = document.querySelector("#web-takeover-state");
        if (tkState) {
            if (tk.error) tkState.textContent = "接管状态：读取失败（" + tk.error + "）";
            else if (!tk.enabled) tkState.textContent = "接管状态：已关闭 · agy 额度耗尽时保持安静";
            else if (tk.active) tkState.textContent = "接管状态：已启用 · 正在接管（agy 没额度了，聊天和记忆都走网页端）";
            else tkState.textContent = "接管状态：已启用 · 待命（agy 还有额度，网页端不动）";
        }
        const keepText = keep.checked_at
            ? ` · 保活 ${keep.ok ? "正常" : "异常"} ${stamp}`
            : " · 保活 未运行";
        webAnnounce(`反代 ${value.url} 正常 · 出口 ${exits} · Cookie ${value.cookies_enabled}/${value.cookies} 启用`
            + ` · 额度耗尽兜底：${value.fallback ? "已开启" : "关闭"}${keepText}`
            + `${keep.error ? "（" + keep.error + "）" : ""}`, !keep.ok);
        webSlots.replaceChildren();
        for (const slot of value.slots || []) {
            const row = webSlots.insertRow();
            row.insertCell().textContent = slot.name || "-";
            row.insertCell().textContent = `${slot.inflight}/${slot.max_concurrent || "-"}`;
            row.insertCell().textContent = `${slot.rpm}/${slot.max_rpm || "-"}`;
            row.insertCell().textContent = `${slot.rph}/${slot.max_rph || "-"}`;
        }
        webModels.replaceChildren(...(value.models || []).map(id => new Option(id, id)));
    } catch (error) {
        webAnnounce(error.message, true);
        const tkState = document.querySelector("#web-takeover-state");
        if (tkState) tkState.textContent = "接管状态：反代服务未运行（勾选框就是当前开关值，勾上会在下次拉取时生效）";
    }
}

if (webSaveCookie) webSaveCookie.addEventListener("click", async () => {
    webSaveCookie.disabled = true;
    try {
        const {value} = await request("/api/webproxy/cookie", {
            method: "POST", headers: {"Content-Type": "application/json"},
            body: JSON.stringify({
                cookie: webCookie.value.trim(),
                label: document.querySelector('[name="web_label"]').value.trim(),
                authuser: document.querySelector('[name="web_authuser"]').valueAsNumber || 0,
            }),
        });
        webCookie.value = "";
        webAnnounce(`Cookie 已保存（id ${value.id}），库里共 ${value.total} 个。接着点一次「连通性测试」确认能出话。`);
        await refreshWebproxy();
    } catch (error) {
        webAnnounce(error.message, true);
    } finally {
        webSaveCookie.disabled = false;
    }
});

if (webTest) webTest.addEventListener("click", async () => {
    webTest.disabled = true;
    webAnnounce("测试中，会走一次完整上游调用（占用一小段额度）…");
    try {
        const {value} = await request("/api/webproxy/test", {
            method: "POST", headers: {"Content-Type": "application/json"}, body: "{}",
        });
        webAnnounce(value.ok
            ? `测试通过 · HTTP ${value.http_code} · ${value.total_ms}ms · 出口 ${value.proxy} · 回话「${value.text}」`
            : `测试失败 · HTTP ${value.http_code} · 出口 ${value.proxy} · ${value.raw}`, !value.ok);
    } catch (error) {
        webAnnounce(error.message, true);
    } finally {
        webTest.disabled = false;
    }
});

if (webRefresh) webRefresh.addEventListener("click", () => refreshWebproxy());

const webTakeover = document.querySelector('[name="WEB_TAKEOVER"]');
if (webTakeover) webTakeover.addEventListener("change", async () => {
    const wanted = webTakeover.checked;
    webTakeover.disabled = true;
    try {
        const current = await request("/api/settings/webproxy");
        state.set("webproxy", await request("/api/settings/webproxy", {
            method: "PUT",
            headers: {"Content-Type": "application/json", "X-Hakimi-Revision": current.revision},
            body: JSON.stringify({...current.value, WEB_TAKEOVER: wanted}),
        }));
        webAnnounce(wanted
            ? "接管已开启：agy 额度耗尽时自动由网页端回答，恢复后自动切回。"
            : "接管已关闭：agy 额度耗尽时不再接管。");
        await refreshWebproxy();
    } catch (error) {
        webTakeover.checked = !wanted;
        webAnnounce(error.message, true);
    } finally {
        webTakeover.disabled = false;
    }
});

async function load() {
    ({value: catalog} = await request("/api/roles"));
    document.querySelector("#admins").textContent = "当前管理员：" + catalog.admins;
    await Promise.all([...sections, "chat_power"].map(async section => {
        state.set(section, await request("/api/settings/" + section));
    }));
    sections.forEach(section => render(section));
    renderChatPower(state.get("chat_power"));
    chatToggle.disabled = false;
    restart.disabled = false;
    if (currentPage === "webproxy") refreshWebproxy();
}
showPage();
load().catch(error => announce(error.message, true));
