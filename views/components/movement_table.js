// The backend owns permissions, original revisions, validation and persistence.
export default function(component) {
    const {data, parentElement, setTriggerValue} = component;
    let state = window.rendaPereneMovementTable;
    if (!state || state.instance !== data.instance) {
        state = {instance: data.instance, sequence: 0, active: null, pending: null, response: 0};
        window.rendaPereneMovementTable = state;
    }
    const currency = value => new Intl.NumberFormat("pt-BR", {style: "currency", currency: "BRL"}).format(value);
    const number = value => value === "" || value == null ? null : Number(value);
    const product = values => {
        const quantity = String(values.quantity ?? "");
        const price = number(values.unit_price);
        if (!/^\d+$/.test(quantity) || price == null || !Number.isFinite(price) || price < 0) return null;
        const [, whole, fraction = "", exponent = "0"] = String(price).match(/^(\d+)(?:\.(\d+))?(?:e([+-]?\d+))?$/i);
        const places = fraction.length - Number(exponent);
        const scale = 10n ** BigInt(Math.max(places, 0));
        const gross = BigInt(quantity) * BigInt(whole + fraction) * 10n ** BigInt(Math.max(-places, 0));
        return Number((gross * 100n + scale / 2n) / scale) / 100;
    };
    const response = data.response;
    if (response && response.sequence > state.response) {
        state.response = response.sequence;
        state.sequence = Math.max(state.sequence, response.sequence);
        state.pending = null;
        if (!response.ok) state.error = response.message;
        else {
            state.error = null;
            if (state.lastKind === "save" || state.lastKind === "cancel") state.active = null;
        }
    }
    const send = (kind, rowKey, values) => {
        const sequence = ++state.sequence;
        state.pending = sequence;
        state.lastKind = kind;
        setTriggerValue("action", {instance: data.instance, sequence, kind, row_key: rowKey, values});
    };
    const columns = [
        ["date", "Data"], ["event", "Evento"], ["ticker", "Ativo"],
        ["quantity", "Quantidade"], ["unit_price", "Valor unitário (R$)"],
        ["fees", "Taxas (R$)"], ["total_value", "Valor total"],
    ];
    const kinds = {BUY: "Compra", SELL: "Venda", SPLIT: "Desdobro / Bonificação", GROUP: "Grupamento"};
    const receipts = {DIVIDEND: "Dividendo", JCP: "JCP", YIELD: "Rendimento"};
    const element = (tag, text, className) => {
        const node = document.createElement(tag);
        if (text != null) node.textContent = text;
        if (className) node.className = className;
        return node;
    };
    const editable = (row, field, values = row.values) => {
        if (!row.editable) return false;
        if (["date", "event", "ticker", "quantity"].includes(field)) return true;
        if (row.source === "dividend") return ["unit_price", "total_value"].includes(field);
        return ["BUY", "SELL"].includes(values.transaction_type) &&
            !(state.active !== row.key && values.transaction_type === "BUY" && Number(values.unit_price) === 0 && Number(values.fees) === 0) &&
            ["unit_price", "fees"].includes(field);
    };
    const begin = (row, field) => {
        if (state.active && state.active !== row.key) return;
        state.active = row.key;
        state.draft = {...row.values};
        if (row.source === "transaction" && state.draft.transaction_type === "BUY" &&
            Number(state.draft.unit_price) === 0 && Number(state.draft.fees) === 0) {
            state.draft.transaction_type = "SPLIT";
        }
        const calculated = product(state.draft);
        state.overrideTotal = calculated == null || calculated !== Number(state.draft.total_value);
        state.totalTouched = calculated != null && state.overrideTotal;
        state.error = null;
        send("begin", row.key);
        render(field);
    };
    const render = focusField => {
        const focusedField = parentElement.getRootNode().activeElement?.dataset?.field;
        const wrapper = element("div", null, "movement-table-scroll");
        const table = element("table", null, "movement-table");
        table.setAttribute("aria-label", "Histórico de movimentações editável");
        const head = element("thead");
        const header = element("tr");
        for (const [, label] of columns) header.append(element("th", label));
        header.append(element("th", "Ações"));
        head.append(header);
        table.append(head);
        const body = element("tbody");
        for (const row of data.rows) {
            const tr = element("tr");
            tr.dataset.rowKey = row.key;
            tr.style.backgroundColor = row.background;
            tr.style.color = row.foreground;
            const active = state.active === row.key;
            const values = active ? state.draft : row.values;
            const inputs = [];
            let totalInput;
            let totalText;
            let overrideInput;
            const label = field => `${field} de ${row.display.ticker} em ${row.display.date}`;
            const updateTotal = () => {
                if (row.source === "dividend") {
                    const calculated = product(values);
                    if (!state.totalTouched && calculated != null) state.overrideTotal = false;
                    if (!state.overrideTotal && calculated != null && totalInput) {
                        values.total_value = calculated;
                        totalInput.value = calculated;
                    }
                    if (overrideInput) overrideInput.checked = state.overrideTotal;
                } else if (totalText) {
                    const kind = values.transaction_type;
                    totalText.textContent = ["SPLIT", "GROUP"].includes(kind) ? currency(0) :
                        currency(Number(values.quantity) * Number(values.unit_price) +
                            (kind === "SELL" ? -1 : 1) * Number(values.fees));
                }
            };
            for (const [field, title] of columns) {
                const td = element("td");
                const canEdit = editable(row, field, values);
                if (active && canEdit) {
                    const input = element(field === "event" ? "select" : "input");
                    input.setAttribute("aria-label", label(title));
                    input.dataset.field = field;
                    const property = field === "event" ? (row.source === "dividend" ? "dividend_type" : "transaction_type") : field;
                    if (field === "event") {
                        for (const [value, text] of Object.entries(row.source === "dividend" ? receipts : kinds)) {
                            const option = element("option", text);
                            option.value = value;
                            input.append(option);
                        }
                    } else {
                        input.type = field === "date" ? "date" : field === "ticker" ? "text" : "number";
                        input.required = row.source === "transaction" || ["date", "ticker", "total_value"].includes(field);
                        if (input.type === "number") {
                            input.min = ["fees", "unit_price"].includes(field) ? "0" : field === "quantity" ? "1" : "0.01";
                            input.step = field === "quantity" ? "1" : "any";
                        }
                    }
                    input.value = values[property] ?? "";
                    input.disabled = state.pending != null && state.lastKind !== "begin";
                    input.addEventListener("input", () => {
                        values[property] = input.value;
                        if (field === "total_value") {
                            state.overrideTotal = true;
                            state.totalTouched = true;
                            if (overrideInput) overrideInput.checked = true;
                        } else updateTotal();
                    });
                    if (field === "event") input.addEventListener("change", () => {
                        values[property] = input.value;
                        if (["SPLIT", "GROUP"].includes(input.value)) values.unit_price = values.fees = 0;
                        render();
                    });
                    if (field === "total_value") totalInput = input;
                    td.append(input);
                    inputs.push(input);
                } else if (active && field === "total_value") {
                    totalText = element("span", row.display[field]);
                    td.append(totalText);
                } else if (canEdit) {
                    const button = element("button", `${row.display[field]} ✏️`, "edit-cell");
                    button.type = "button";
                    button.setAttribute("aria-label", `Editar ${label(title)}`);
                    button.disabled = state.active != null || state.pending != null;
                    button.addEventListener("click", () => begin(row, field));
                    td.append(button);
                } else if (active && row.source === "transaction" && ["unit_price", "fees"].includes(field)) {
                    td.textContent = currency(Number(values[field]));
                } else {
                    td.textContent = row.display[field];
                }
                tr.append(td);
            }
            const actions = element("td", null, "movement-actions");
            if (active) {
                if (row.source === "dividend") {
                    const toggle = element("label", null, "total-toggle");
                    overrideInput = element("input");
                    overrideInput.type = "checkbox";
                    overrideInput.checked = state.overrideTotal;
                    overrideInput.addEventListener("change", () => {
                        state.overrideTotal = overrideInput.checked;
                        state.totalTouched = overrideInput.checked;
                        updateTotal();
                    });
                    toggle.append(overrideInput, document.createTextNode("Ajustar total"));
                    actions.append(toggle);
                }
                const save = element("button", "Salvar", "save-row");
                save.type = "button";
                save.disabled = state.pending != null;
                save.addEventListener("click", () => {
                    const quantity = number(values.quantity);
                    if (quantity != null && (!Number.isSafeInteger(quantity) || quantity <= 0)) {
                        state.error = "Informe uma quantidade inteira e positiva de ações.";
                        render();
                        return;
                    }
                    if (inputs.some(input => !input.reportValidity())) return;
                    const submitted = {...values};
                    for (const field of ["quantity", "unit_price", "fees", "total_value"]) {
                        if (field in submitted) submitted[field] = number(submitted[field]);
                    }
                    if (row.source === "dividend" && !state.overrideTotal) submitted.total_value = null;
                    if (submitted.transaction_type === "SPLIT") submitted.transaction_type = "BUY";
                    send("save", row.key, submitted);
                    render();
                });
                const cancel = element("button", "Cancelar", "cancel-row");
                cancel.type = "button";
                cancel.disabled = state.pending != null;
                cancel.addEventListener("click", () => { send("cancel", row.key); render(); });
                actions.append(save, cancel);
            } else if (!row.editable) {
                const lock = element("span", "🔒");
                lock.title = row.reason;
                lock.setAttribute("aria-label", "Movimentação protegida");
                actions.append(lock);
            }
            tr.append(actions);
            body.append(tr);
            if (active && state.error) {
                const errorRow = element("tr");
                const error = element("td", state.error, "movement-error");
                error.colSpan = columns.length + 1;
                error.setAttribute("role", "alert");
                errorRow.append(error);
                body.append(errorRow);
            }
            if (active) updateTotal();
        }
        table.append(body);
        wrapper.append(table);
        let root = parentElement.querySelector(".movement-root");
        if (!root) {
            root = element("div", null, "movement-root");
            parentElement.append(root);
        }
        root.replaceChildren(wrapper);
        const nextFocus = focusField || focusedField;
        if (nextFocus) root.querySelector(`[data-field="${nextFocus}"]`)?.focus({preventScroll: true});
    };
    render();
}
