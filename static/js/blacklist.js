// =====================================================
// ファイル名: static/js/blacklist.js
// 目的： ブラックリスト
// =====================================================

document.addEventListener("DOMContentLoaded", () => {
    // --- ▼ SECTION 01: BrackList登録 ▼ ---
    const fileInput = document.getElementById("blacklistCsvFileInput");
    const fileName  = document.getElementById("blacklistCsvFileName");
    const uploadBtn = document.getElementById("blacklistCsvUploadBtn");

    if (fileInput && fileName && uploadBtn) {

        // ファイル選択（テキストクリック）
        fileName.addEventListener("click", () => {
            fileInput.click();
        });

        // ファイル名表示
        fileInput.addEventListener("change", () => {
            if (fileInput.files.length > 0) {
                fileName.value = fileInput.files[0].name;
            }
        });

        // CSVアップロード
        uploadBtn.addEventListener("click", async () => {

            if (!fileInput.files.length) {
                alert("CSVファイルを選択してください");
                return;
            }

            // ★ トップCSVと同じ：Globalプルダウンから country_code を取得
            const globalRegionEl = document.getElementById("globalRegion");
            if (!globalRegionEl || !globalRegionEl.value) {
                alert("リージョンが取得できません");
                return;
            }

            const formData = new FormData();
            formData.append("file", fileInput.files[0]);
            formData.append("country_code", globalRegionEl.value);

            try {
                const res = await fetch("/blacklist/import", {
                    method: "POST",
                    body: formData
                });

                const data = await res.json();

                if (data.status !== "success") {

                    // CSV形式エラーなどは confirm モーダルで明示
                    if (data.message) {
                        await showConfirmModal({
                            contentHtml: `
                                <h3>CSV形式エラー</h3>

                                <p>このCSVは使用できません。</p>

                                <p>
                                    ブラックリスト登録は、<br>
                                    専用の初期CSVファイルをダウンロードして作成してください。
                                </p>

                                <div class="ui-confirm-actions">
                                    <button
                                        class="ui-confirm-btn ui-confirm-btn-primary"
                                        data-confirm="ok">
                                        OK
                                    </button>
                                </div>
                            `
                        });
                    } else {
                        alert("CSV取り込みに失敗しました");
                    }

                    return;
                }

                alert(
                    "ブラックリストCSV取り込み完了\n\n" +

                    "[ASIN]\n" +
                    `取り込み前件数：${data.asin.before}\n` +
                    `今回追加件数：${data.asin.import}\n` +
                    `現在件数：${data.asin.after}\n\n` +

                    "[BRAND]\n" +
                    `取り込み前件数：${data.brand.before}\n` +
                    `今回追加件数：${data.brand.import}\n` +
                    `現在件数：${data.brand.after}`
                );

                loadBrandList(); 
                loadAsinList();  
                
                // リセット
                fileInput.value = "";
                fileName.value  = "";

            } catch (e) {
                alert("通信エラーが発生しました");
            }
        });
    }

    // --- ▼ SECTION 02: CSV Output ▼ ---
    document.getElementById("blacklistCsvExportBtn")?.addEventListener("click", () => {
        const globalRegionEl = document.getElementById("globalRegion");
        if (!globalRegionEl || !globalRegionEl.value) {
            alert("リージョンが取得できません");
            return;
        }

        window.location.href = `/blacklist/export/${globalRegionEl.value}`;
    });

    // --- ▼ SECTION 02.5: 初期CSVテンプレートダウンロード ▼ ---
    document.getElementById("blacklistCsvTemplateBtn")?.addEventListener("click", () => {
        const globalRegionEl = document.getElementById("globalRegion");
        if (!globalRegionEl || !globalRegionEl.value) {
            alert("リージョンが取得できません");
            return;
        }

        window.location.href = `/blacklist/template/${globalRegionEl.value}`;
    });

    // --- ▼ SECTION 03: DataTable 初期化 ▼ ---
    const brandTableEl = document.getElementById("brandTable");
    const asinTableEl  = document.getElementById("asinTable");

    let brandTable = null; 
    if (brandTableEl) {
        brandTable = $('#brandTable').DataTable({
            pageLength: 100,
            scrollY: "500px",
            // scrollX: true,
            scrollCollapse: true,
            paging: true,   

            autoWidth: false,
            columnDefs: [
                { width: "30%", targets: 0 },
                { width: "40%", targets: 1 },
                { width: "20%", targets: 2 },
                { width: "10%", targets: 3 }
            ]  
        });
        setTimeout(() => {
            brandTable.columns.adjust();
        }, 100);        
    }

    let asinTable = null; 
    if (asinTableEl) {
        $('#asinTable').DataTable({
            pageLength: 100,
            scrollY: "500px",
            // scrollX: true,
            scrollCollapse: true,
            paging: true,   

            autoWidth: false,
            columnDefs: [
                { width: "30%", targets: 0 },
                { width: "40%", targets: 1 },
                { width: "20%", targets: 2 },
                { width: "10%", targets: 3 }
            ]                     
        });
        setTimeout(() => {
            $('#asinTable').DataTable().columns.adjust();
        }, 100);        
    }   

    if (brandTable) {

        const interval = setInterval(() => {
            const el = document.getElementById("globalRegion");

            if (el && el.value) {
                clearInterval(interval);
                loadBrandList();
                loadAsinList();
                loadReportCandidates();
                loadWordList();
            }
        }, 200);

    }

    document.getElementById("globalRegion")?.addEventListener("change", () => {
        loadBrandList();
        loadAsinList();
        loadReportCandidates();
        loadWordList();
    });

    // --- ▼ SECTION 05-B: NGワード（JP側タイトルの部分一致で出品しない） ▼ ---
    const wordTableEl = document.getElementById("wordTable");
    let wordTable = null;
    if (wordTableEl) {
        wordTable = $('#wordTable').DataTable({
            pageLength: 100,
            scrollY: "500px",
            scrollCollapse: true,
            paging: true,
            autoWidth: false,
            order: [],
            columnDefs: [
                { width: "15%", targets: 0 },
                { width: "30%", targets: 1 },
                { width: "30%", targets: 2 },
                { width: "15%", targets: 3 },
                { width: "10%", targets: 4, orderable: false }
            ]
        });
    }

    function escapeHtml(s) {
        return String(s ?? "").replace(/[&<>"']/g, c => ({
            "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"
        }[c]));
    }

    async function loadWordList() {
        if (!wordTable) return;
        const el = document.getElementById("globalRegion");
        const country_code = el ? el.value : null;
        if (!country_code) return;

        const marketLabel = document.getElementById("newWordScopeMarketLabel");
        if (marketLabel) marketLabel.textContent = `${country_code.toUpperCase()} のみ`;

        let data;
        try {
            const res = await fetch(`/blacklist/word/${country_code}`);
            data = await res.json();
            if (!res.ok || data.status !== "success") throw new Error(data.message || res.status);
        } catch (e) {
            console.error("blacklist/word load error:", e);
            showToast("NGワード一覧の取得に失敗しました");
            return;
        }

        wordTable.clear();
        (data.rows || []).forEach(row => {
            const scopeLabel = row.scope === "all" ? "共通" : `${country_code.toUpperCase()} のみ`;
            const node = wordTable.row.add([
                scopeLabel,
                escapeHtml(row.word),
                escapeHtml(row.note || ""),
                escapeHtml(row.created_at || ""),
                // ※ btn-edit / btn-save / btn-cancel / btn-delete はブランド・ASIN用の共通クリック処理が
                //   拾ってしまうので、NGワードは別のクラス名にする
                `<button class="btn-blue btn-word-edit">編集</button>
                 <button class="btn-blue btn-word-save" style="display:none;">保存</button>
                 <button class="btn-blue btn-word-cancel" style="display:none;">キャンセル</button>
                 <button class="btn-red btn-word-delete">削除</button>`
            ]).node();
            node.dataset.id = row.id;
            node.dataset.word = row.word;
            node.dataset.scope = row.scope;
            node.dataset.note = row.note || "";
        });
        wordTable.draw();
    }

    document.getElementById("addWordBtn")?.addEventListener("click", async () => {
        const btn = document.getElementById("addWordBtn");
        const word = document.getElementById("newWord").value.trim();
        const note = document.getElementById("newWordNote").value.trim();
        const scope = document.querySelector('input[name="newWordScope"]:checked')?.value || "all";
        const el = document.getElementById("globalRegion");
        const country_code = el ? el.value : null;

        if (!word) {
            alert("NGワードを入力してください");
            return;
        }
        if (!country_code) {
            alert("リージョンが取得できません");
            return;
        }

        const scopeText = scope === "all" ? "共通（全マーケット）" : `${country_code.toUpperCase()} のみ`;
        if (!confirm(`NGワード「${word}」を ${scopeText} で追加しますか？\n\nJP側タイトルにこのワードを含む商品はすぐにINACTIVEになり、出品中ならAmazonから取り下げます。`)) return;

        btn.disabled = true;
        btn.textContent = "追加中...";
        try {
            const res = await fetch("/blacklist/word/add", {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({ country_code, word, note, scope })
            });
            const data = await res.json().catch(() => ({}));
            if (!res.ok || data.status !== "ok") {
                alert(data.message || "追加に失敗しました");
                return;
            }
            showToast("追加しました（該当商品の停止を開始しました）");
            document.getElementById("newWord").value = "";
            document.getElementById("newWordNote").value = "";
            loadWordList();
        } catch (e) {
            console.error("blacklist/word add error:", e);
            showToast("通信エラーが発生しました");
        } finally {
            btn.disabled = false;
            btn.textContent = "追加";
        }
    });

    function wordScopeLabel(scope) {
        const cc = (document.getElementById("globalRegion")?.value || "").toUpperCase();
        return scope === "all" ? "共通" : `${cc} のみ`;
    }

    function setWordRowEditing(tr, editing) {
        tr.querySelector(".btn-word-edit").style.display = editing ? "none" : "inline-block";
        tr.querySelector(".btn-word-delete").style.display = editing ? "none" : "inline-block";
        tr.querySelector(".btn-word-save").style.display = editing ? "inline-block" : "none";
        tr.querySelector(".btn-word-cancel").style.display = editing ? "inline-block" : "none";
    }

    function renderWordRowView(tr) {
        const cells = tr.querySelectorAll("td");
        cells[0].textContent = wordScopeLabel(tr.dataset.scope);
        cells[1].textContent = tr.dataset.word;
        cells[2].textContent = tr.dataset.note;
        setWordRowEditing(tr, false);
        // 並べ替え・検索が編集後の値で動くよう DataTables の内部データも更新
        wordTable?.row(tr).invalidate("dom");
    }

    // --- 編集 / キャンセル / 保存（ワード・範囲・メモ全部編集可） ---
    wordTableEl?.addEventListener("click", async (e) => {
        const tr = e.target.closest("tr");
        if (!tr) return;
        const cells = tr.querySelectorAll("td");

        if (e.target.classList.contains("btn-word-edit")) {
            const cc = (document.getElementById("globalRegion")?.value || "").toUpperCase();
            cells[0].innerHTML = `
                <select class="word-edit-scope">
                    <option value="all"${tr.dataset.scope === "all" ? " selected" : ""}>共通</option>
                    <option value="market"${tr.dataset.scope === "market" ? " selected" : ""}>${escapeHtml(cc)} のみ</option>
                </select>`;
            cells[1].innerHTML = `<input type="text" class="word-edit-word" style="width:100%;" value="${escapeHtml(tr.dataset.word)}">`;
            cells[2].innerHTML = `<input type="text" class="word-edit-note" style="width:100%;" value="${escapeHtml(tr.dataset.note)}">`;
            setWordRowEditing(tr, true);
            return;
        }

        if (e.target.classList.contains("btn-word-cancel")) {
            renderWordRowView(tr);
            return;
        }

        if (e.target.classList.contains("btn-word-save")) {
            const scope = cells[0].querySelector(".word-edit-scope")?.value || tr.dataset.scope;
            const word = (cells[1].querySelector(".word-edit-word")?.value || "").trim();
            const note = (cells[2].querySelector(".word-edit-note")?.value || "").trim();
            const country_code = document.getElementById("globalRegion")?.value || null;

            if (!word) {
                alert("NGワードを入力してください");
                return;
            }

            const wordChanged = word !== tr.dataset.word;
            const scopeChanged = scope !== tr.dataset.scope;
            if (!wordChanged && !scopeChanged && note === tr.dataset.note) {
                renderWordRowView(tr);
                return;
            }

            const lines = [];
            if (wordChanged) lines.push(`ワード：${tr.dataset.word} → ${word}`);
            if (scopeChanged) lines.push(`範囲：${wordScopeLabel(tr.dataset.scope)} → ${wordScopeLabel(scope)}`);
            if (note !== tr.dataset.note) lines.push(`メモ：${tr.dataset.note || "（なし）"} → ${note || "（なし）"}`);
            const effect = (wordChanged || scopeChanged)
                ? "\n\n保存するとすぐに反映します（新しい条件に該当する商品は停止・取り下げ、外れた商品は停止解除）。"
                : "";
            if (!confirm(`NGワードを変更しますか？\n\n${lines.join("\n")}${effect}`)) return;

            const btn = e.target;
            btn.disabled = true;
            btn.textContent = "保存中...";
            try {
                const res = await fetch("/blacklist/word/update", {
                    method: "POST",
                    headers: { "Content-Type": "application/json" },
                    body: JSON.stringify({ id: tr.dataset.id, country_code, word, note, scope })
                });
                const data = await res.json().catch(() => ({}));
                if (!res.ok || data.status !== "ok") {
                    alert(data.message || "保存に失敗しました");
                    return;
                }
                tr.dataset.word = word;
                tr.dataset.scope = scope;
                tr.dataset.note = note;
                renderWordRowView(tr);
                showToast("保存しました");
            } catch (err) {
                console.error("blacklist/word update error:", err);
                showToast("通信エラーが発生しました");
            } finally {
                btn.disabled = false;
                btn.textContent = "保存";
            }
            return;
        }
    });

    wordTableEl?.addEventListener("click", async (e) => {
        if (!e.target.classList.contains("btn-word-delete")) return;
        const tr = e.target.closest("tr");
        if (!tr) return;

        const scopeText = tr.dataset.scope === "all" ? "共通" : "このマーケットのみ";
        if (!confirm(`NGワード「${tr.dataset.word}」（${scopeText}）を削除しますか？\n\nこのワードで止まっていた商品は停止が解除され、次の価格更新で出品状態が決まります。`)) return;

        const el = document.getElementById("globalRegion");
        const country_code = el ? el.value : null;

        e.target.disabled = true;
        e.target.textContent = "削除中...";
        try {
            const res = await fetch("/blacklist/word/delete", {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({ id: tr.dataset.id, country_code })
            });
            const data = await res.json().catch(() => ({}));
            if (!res.ok || data.status !== "ok") {
                showToast(`削除に失敗しました: ${data.message || res.status}`);
                e.target.disabled = false;
                e.target.textContent = "削除";
                return;
            }
            wordTable.row(tr).remove().draw(false);
            showToast("削除しました");
        } catch (err) {
            console.error("blacklist/word delete error:", err);
            showToast("通信エラーが発生しました");
            e.target.disabled = false;
            e.target.textContent = "削除";
        }
    });

    // --- ▼ SECTION 04: Brand一覧取得 ▼ ---
    async function loadBrandList() {
        const el = document.getElementById("globalRegion");
        const country_code = el ? el.value : null;
        if (!country_code) return;

        let data;
        try {
            const res = await fetch(`/blacklist/brand/${country_code}`);
            data = await res.json();
        } catch (e) {
            console.error("blacklist/brand load error:", e);
            showToast("ブランド一覧の取得に失敗しました");
            return;
        }

        const rows = data.rows || [];
        const table = brandTable;

        table.clear();

        rows.forEach(row => {

            const node = table.row.add([

                row.brand,
                `<span class="note-text">${row.note || ""}</span>`,
                row.created_at,
                `
                <button class="btn-blue btn-edit">編集</button>
                <button class="btn-blue btn-save" style="display:none;">保存</button>
                <button class="btn-cancel btn-cancel-action" style="display:none;">キャンセル</button>
                <button class="btn-delete btn-delete-action">削除</button>
                `
            ]).node();

            node.dataset.id = row.id;
        });

        table.draw();
    }

    // --- ▼ SECTION 05: ASIN一覧取得 ▼ ---
    async function loadAsinList() {
        const el = document.getElementById("globalRegion");
        const country_code = el ? el.value : null;
        if (!country_code) return;

        let data;
        try {
            const res = await fetch(`/blacklist/asin/${country_code}`);
            data = await res.json();
        } catch (e) {
            console.error("blacklist/asin load error:", e);
            showToast("ASIN一覧の取得に失敗しました");
            return;
        }

        const rows = data.rows || [];
        const table = $('#asinTable').DataTable();

        table.clear();

        rows.forEach(row => {

            const node = table.row.add([
                
                row.asin,
                `<span class="note-text">${row.note || ""}</span>`,
                row.created_at,
                `
                <button class="btn-blue btn-edit">編集</button>
                <button class="btn-blue btn-save" style="display:none;">保存</button>
                <button class="btn-cancel btn-cancel-action" style="display:none;">キャンセル</button>
                <button class="btn-delete btn-delete-action">削除</button>
                `
            ]).node();

            node.dataset.id = row.id;
        });

        table.draw();
    }

    // --- ▼ SECTION 06:  ▼ ---
    document.querySelectorAll(".bl-tab").forEach(btn => {
        btn.addEventListener("click", () => {

            document.querySelectorAll(".bl-tab").forEach(b => b.classList.remove("active"));
            document.querySelectorAll(".bl-tab-content").forEach(c => c.classList.remove("active"));

            btn.classList.add("active");
            const target = document.getElementById("tab-" + btn.dataset.tab);
            target.classList.add("active");

            // ←ここが追加部分
            setTimeout(() => {
                if (btn.dataset.tab === "word" && wordTable) {
                    wordTable.columns.adjust();
                } else if (btn.dataset.tab === "brand") {
                    brandTable.columns.adjust();
                } else if (btn.dataset.tab === "asin") {
                    $('#asinTable').DataTable().columns.adjust();
                } else if (btn.dataset.tab === "report" && reportCandidateTable) {
                    reportCandidateTable.columns.adjust();
                }
            }, 50);

            const commonForm = document.getElementById("commonForm");

            if (btn.dataset.tab === "report") {
                if (commonForm) commonForm.style.display = "none";
                loadReportCandidates();
            } else if (btn.dataset.tab === "word") {
                // NGワードはタブ内に専用フォーム（範囲の選択がある）
                if (commonForm) commonForm.style.display = "none";
                loadWordList();
            } else {
                if (commonForm) commonForm.style.display = "flex";
                const input = document.getElementById("newMain");
                input.placeholder = btn.dataset.tab === "brand" ? "Brand" : "ASIN";
            }
        });
    });

    // --- ▼ SECTION 07: Blacklist 操作まとめ ▼ ---
    document.addEventListener("click", async (e) => {

        const tr = e.target.closest("tr");
        if (!tr) return;

        const cells = tr.querySelectorAll("td");

        // =========================
        // 編集
        // =========================
        if (e.target.classList.contains("btn-edit")) {

            const mainText = cells[0].textContent;
            const noteText = cells[1].textContent;

            tr.dataset.originalMain = mainText;
            tr.dataset.originalNote = noteText;

            cells[0].innerHTML = `<input type="text" class="edit-main" value="${mainText}">`;
            cells[1].innerHTML = `<input type="text" class="edit-note" value="${noteText}">`;

            tr.querySelector(".btn-edit").style.display = "none";
            tr.querySelector(".btn-save").style.display = "inline-block";
            tr.querySelector(".btn-cancel").style.display = "inline-block";
        }

        // =========================
        // キャンセル
        // =========================
        if (e.target.classList.contains("btn-cancel")) {

            const main = tr.dataset.originalMain;
            const note = tr.dataset.originalNote;

            cells[0].textContent = main;
            cells[1].innerHTML = `<span class="note-text">${note}</span>`;

            // tr.querySelector(".btn-edit").style.display = "inline-block";
            // tr.querySelector(".btn-save").style.display = "none";
            // tr.querySelector(".btn-cancel").style.display = "none";
            (tr.querySelector(".btn-edit")   || {}).style && (tr.querySelector(".btn-edit").style.display = "inline-block");  // ここを修正
            (tr.querySelector(".btn-save")   || {}).style && (tr.querySelector(".btn-save").style.display = "none");          // ここを修正
            (tr.querySelector(".btn-cancel") || {}).style && (tr.querySelector(".btn-cancel").style.display = "none");        // ここを修正            
        }

        // =========================
        // 保存
        // =========================
        if (e.target.classList.contains("btn-save")) {

            const row_id = tr.dataset.id;

            const main = cells[0].querySelector("input")
                ? cells[0].querySelector("input").value
                : cells[0].textContent;

            const note = cells[1].querySelector("input")
                ? cells[1].querySelector("input").value
                : cells[1].textContent;

            const el = document.getElementById("globalRegion");
            const country_code = el ? el.value : null;

            const res = await fetch("/blacklist/update", {
                method: "POST",
                headers: {
                    "Content-Type": "application/json"
                },
                body: JSON.stringify({
                    id: row_id,
                    country_code: country_code,
                    main: main,
                    note: note,
                    target: document.querySelector(".bl-tab.active")?.dataset.tab
                })
            });

            const data = await res.json();

            if (data.status !== "ok") {  
                alert(data.message);
                return;
            }            

            cells[0].textContent = main;
            cells[1].innerHTML = `<span class="note-text">${note}</span>`;

            tr.querySelector(".btn-edit").style.display = "inline-block";
            tr.querySelector(".btn-save").style.display = "none";
            tr.querySelector(".btn-cancel").style.display = "none";
        }

        // =========================
        // 削除
        // =========================
        if (e.target.classList.contains("btn-delete")) {

            const row_id = tr.dataset.id;
            const main = cells[0].textContent;

            if (!confirm(`削除しますか？\n\n${main}`)) return;

            const el = document.getElementById("globalRegion");
            const country_code = el ? el.value : null;

            try {
                const res = await fetch("/blacklist/delete", {
                    method: "POST",
                    headers: {
                        "Content-Type": "application/json"
                    },
                    body: JSON.stringify({
                        id: row_id,
                        country_code: country_code,
                        target: document.querySelector(".bl-tab.active")?.dataset.tab
                    })
                });

                const data = await res.json().catch(() => ({}));

                if (!res.ok || data.status === "error") {
                    showToast(`削除に失敗しました: ${data.message || res.status}`);
                    return;
                }

                $(tr).closest('table').DataTable().row(tr).remove().draw(false);
            } catch (e) {
                console.error("blacklist delete error:", e);
                showToast("通信エラーが発生しました");
            }
        }

    });

    // --- ▼ 追加ボタン処理（ここ追加） ▼ ---
    document.getElementById("addBtn")?.addEventListener("click", async () => {

        const main = document.getElementById("newMain").value.trim();
        const note = document.getElementById("newNote").value.trim();

        if (!main) {
            alert("値を入力してください");
            return;
        }

        const el = document.getElementById("globalRegion");
        const country_code = el ? el.value : null;

        if (!country_code) {
            alert("リージョンが取得できません");
            return;
        }

        const res = await fetch("/blacklist/add", {
            method: "POST",
            headers: {
                "Content-Type": "application/json"
            },
            body: JSON.stringify({
                id: 0,   // ←新規なのでダミー
                country_code: country_code,
                main: main,
                note: note,
                target: document.querySelector(".bl-tab.active")?.dataset.tab
            })
        });

        const data = await res.json();

        if (data.status !== "ok") {
            alert(data.message || "追加失敗");
            return;
        }

        showToast("追加しました");

        // リロード
        loadBrandList();
        loadAsinList();

        // 入力クリア
        document.getElementById("newMain").value = "";
        document.getElementById("newNote").value = "";
    });

    // --- ▼ トースト表示（ここ追加） ▼ ---
    function showToast(msg) {
        let toast = document.createElement("div");
        toast.textContent = msg;

        Object.assign(toast.style, {
            position: "fixed",
            bottom: "30px",
            right: "30px",
            background: "#333",
            color: "#fff",
            padding: "12px 18px",
            borderRadius: "6px",
            fontSize: "14px",
            zIndex: 9999,
            opacity: 0,
            transition: "opacity 0.3s"
        });

        document.body.appendChild(toast);

        setTimeout(() => toast.style.opacity = 1, 10);

        setTimeout(() => {
            toast.style.opacity = 0;
            setTimeout(() => toast.remove(), 300);
        }, 2000);
    }

    // --- ▼ SECTION 08: レポート分析（低閲覧数ASIN削除候補） ▼ ---
    let reportCandidateTable = null;
    const reportCandidateTableEl = document.getElementById("reportCandidateTable");

    if (reportCandidateTableEl) {
        reportCandidateTable = $('#reportCandidateTable').DataTable({
            pageLength: 100,
            scrollY: "500px",
            scrollCollapse: true,
            paging: true,
            autoWidth: false,
            columnDefs: [
                { orderable: false, targets: 0, width: "5%" },
                { width: "20%", targets: 1 },
                { width: "15%", targets: 2 },
                { width: "15%", targets: 3 },
                { width: "22%", targets: 4 },
                { width: "23%", targets: 5 }
            ]
        });
    }

    async function loadReportCandidates() {
        const el = document.getElementById("globalRegion");
        const country_code = el ? el.value : null;
        if (!country_code || !reportCandidateTable) return;

        let data;
        try {
            const res = await fetch(`/blacklist/report_candidates/${country_code}`);
            data = await res.json();
        } catch (e) {
            console.error("blacklist/report_candidates load error:", e);
            showToast("低セッションASIN一覧の取得に失敗しました");
            return;
        }

        const rows = data.rows || [];

        reportCandidateTable.clear();

        rows.forEach(row => {
            const node = reportCandidateTable.row.add([
                `<input type="checkbox" class="report-candidate-check">`,
                row.asin,
                row.sessions,
                `${row.period_days}日`,
                row.listed_created_at || "-",
                row.checked_at
            ]).node();

            node.dataset.asin = row.asin;
        });

        reportCandidateTable.draw();
    }

    // --- ▼ レポートCSVアップロード（セラセンから手動DLしたビジネスレポートを取込） ▼ ---
    const reportCsvFileInput = document.getElementById("reportCsvFileInput");
    const reportCsvFileName  = document.getElementById("reportCsvFileName");

    if (reportCsvFileInput && reportCsvFileName) {
        reportCsvFileName.addEventListener("click", () => {
            reportCsvFileInput.click();
        });

        reportCsvFileInput.addEventListener("change", () => {
            if (reportCsvFileInput.files.length > 0) {
                reportCsvFileName.value = reportCsvFileInput.files[0].name;
            }
        });
    }

    document.getElementById("reportUploadBtn")?.addEventListener("click", async () => {
        const el = document.getElementById("globalRegion");
        const country_code = el ? el.value : null;
        const statusEl = document.getElementById("reportUploadStatus");

        if (!country_code) {
            alert("リージョンが取得できません");
            return;
        }

        if (!reportCsvFileInput.files.length) {
            alert("ビジネスレポートCSVを選択してください");
            return;
        }

        const period_days = parseInt(document.getElementById("reportPeriodDays").value, 10) || 30;
        const threshold = parseInt(document.getElementById("reportThreshold").value, 10) || 0;
        const min_days_listed = parseInt(document.getElementById("reportMinDaysListed").value, 10) || 0;

        const formData = new FormData();
        formData.append("file", reportCsvFileInput.files[0]);
        formData.append("country_code", country_code);
        formData.append("period_days", period_days);
        formData.append("threshold", threshold);
        formData.append("min_days_listed", min_days_listed);

        if (statusEl) statusEl.textContent = "取込中...";

        try {
            const res = await fetch("/blacklist/report_candidates/upload", {
                method: "POST",
                body: formData
            });

            const data = await res.json();

            if (data.status !== "success") {
                if (statusEl) statusEl.textContent = data.message || "取込に失敗しました";
                alert(data.message || "取込に失敗しました");
                return;
            }

            if (statusEl) {
                statusEl.textContent =
                    `取込完了（レポート${data.matched_asin_count}件 / 出品中${data.listed_asin_count}件 / 一致${data.overlap_count}件 / 候補${data.candidate_count}件）`;
            }

            reportCsvFileInput.value = "";
            reportCsvFileName.value = "";

            loadReportCandidates();
        } catch (e) {
            if (statusEl) statusEl.textContent = "通信エラーが発生しました";
        }
    });

    document.getElementById("reportSelectAll")?.addEventListener("change", (e) => {
        document.querySelectorAll(".report-candidate-check").forEach(cb => {
            cb.checked = e.target.checked;
        });
    });

    document.getElementById("reportRegisterBtn")?.addEventListener("click", async () => {
        const el = document.getElementById("globalRegion");
        const country_code = el ? el.value : null;

        if (!country_code) {
            alert("リージョンが取得できません");
            return;
        }

        const asins = [];
        document.querySelectorAll("#reportCandidateTable tbody tr").forEach(tr => {
            const cb = tr.querySelector(".report-candidate-check");
            if (cb && cb.checked) asins.push(tr.dataset.asin);
        });

        if (!asins.length) {
            alert("登録するASINを選択してください");
            return;
        }

        if (!confirm(`選択した${asins.length}件をブラックリストに登録します。\nよろしいですか？`)) return;

        const res = await fetch("/blacklist/report_candidates/register", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ country_code, asins })
        });

        const data = await res.json();

        if (data.status !== "ok") {
            alert(data.message || "登録に失敗しました");
            return;
        }

        showToast(`${data.registered}件をブラックリストに登録しました`);
        loadReportCandidates();
        loadAsinList();
    });

}); // DOMC終了
 






