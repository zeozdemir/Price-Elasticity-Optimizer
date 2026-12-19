/* dashboard.js  –  PriceOptix Action-Focused UI (Monthly Revenue + 3 Buckets + Product Modal) */
(function () {
  "use strict";

  let uploadedFiles = [];
  let activeCurrency = "₺";
  let authMode = "login";
  let currentRecommendations = null;
  let activeModalProduct = null;
  let activeModalOpt = null;
  let simDebounce = null;
  let globalCostDebounce = null;

  /* ── Formatters & Helpers ──────────────────────────────────────────────── */
  function fmt_currency(v, cur) {
    if (v == null || isNaN(v)) return "—";
    const c = cur || activeCurrency;
    const num = parseFloat(v);
    const sign = num < 0 ? "-" : "";
    const abs = Math.abs(num);
    if (abs >= 1_000_000) return sign + c + (abs / 1_000_000).toFixed(2) + "M";
    if (abs >= 1_000) return sign + c + (abs / 1_000).toFixed(1) + "K";
    return sign + c + abs.toFixed(2);
  }

  function fmt_price(v, cur) {
    if (v == null || isNaN(v)) return "—";
    const c = cur || activeCurrency;
    const num = parseFloat(v);
    const sign = num < 0 ? "-" : "";
    return sign + c + Math.abs(num).toLocaleString("tr-TR", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  }

  function fmt_num(v, decimals = 2) {
    if (v == null || isNaN(v)) return "—";
    return parseFloat(v).toFixed(decimals);
  }

  function fmt_size(bytes) {
    if (bytes >= 1024 * 1024) return (bytes / (1024 * 1024)).toFixed(1) + " MB";
    return (bytes / 1024).toFixed(0) + " KB";
  }

  function escHtml(str) {
    return String(str)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function el(id) { return document.getElementById(id); }
  function setText(id, txt) { const e = el(id); if (e) e.textContent = txt; }

  function updateCurrencySymbols() {
    document.querySelectorAll(".cur-sym").forEach(span => {
      span.textContent = activeCurrency;
    });
  }

  async function fetchJSON(url, options) {
    try {
      const res = await fetch(url, options);
      const data = await res.json().catch(() => null);
      if (!res.ok) return null;
      return data;
    } catch (err) {
      console.error("fetchJSON error:", url, err);
      return null;
    }
  }

  /* ── Screen Switching ──────────────────────────────────────────────────── */
  function showScreen(name) {
    ["auth-screen", "upload-screen", "dashboard"].forEach(id => {
      const node = el(id);
      if (!node) return;
      if (id === name) node.classList.remove("hidden");
      else node.classList.add("hidden");
    });
  }

  /* ── Unit Economics Query Builders ─────────────────────────────────────── */
  function getGlobalEconomicsQuery() {
    const marginInput = el("global-margin-input");
    const commEl = el("commission-input");
    const shipEl = el("shipping-input");
    const retEl = el("return-input");
    const vatEl = el("vat-input");

    const marginFrac = marginInput && marginInput.value !== "" ? (parseFloat(marginInput.value) / 100) : 0.35;
    const costMargin = Math.min(0.99, Math.max(0.01, 1.0 - marginFrac));
    const commRate = commEl && commEl.value !== "" ? Math.max(0, parseFloat(commEl.value) / 100) : 0;
    const shipCost = shipEl && shipEl.value !== "" ? Math.max(0, parseFloat(shipEl.value)) : 0;
    const retRate = retEl && retEl.value !== "" ? Math.max(0, parseFloat(retEl.value) / 100) : 0;
    const vatRate = vatEl && vatEl.value !== "" ? Math.max(0, parseFloat(vatEl.value) / 100) : 0;

    const qs = new URLSearchParams();
    qs.set("cost_margin", costMargin.toFixed(2));
    if (!isNaN(commRate)) qs.set("commission_rate", commRate.toFixed(4));
    if (!isNaN(shipCost)) qs.set("shipping_cost", shipCost.toFixed(2));
    if (!isNaN(retRate)) qs.set("return_rate", retRate.toFixed(4));
    if (!isNaN(vatRate)) qs.set("vat_rate", vatRate.toFixed(4));
    return qs.toString();
  }

  function getModalEconomicsQuery() {
    const marginInput = el("global-margin-input");
    const customCostEl = el("pm-custom-cost");
    const commEl = el("pm-commission");
    const shipEl = el("pm-shipping");
    const retEl = el("pm-return");
    const vatEl = el("pm-vat");

    const marginFrac = marginInput && marginInput.value !== "" ? (parseFloat(marginInput.value) / 100) : 0.35;
    const costMargin = Math.min(0.99, Math.max(0.01, 1.0 - marginFrac));

    const customCostVal = customCostEl && customCostEl.value !== "" ? parseFloat(customCostEl.value) : null;
    const commRate = commEl && commEl.value !== "" ? Math.max(0, parseFloat(commEl.value) / 100) : 0;
    const shipCost = shipEl && shipEl.value !== "" ? Math.max(0, parseFloat(shipEl.value)) : 0;
    const retRate = retEl && retEl.value !== "" ? Math.max(0, parseFloat(retEl.value) / 100) : 0;
    const vatRate = vatEl && vatEl.value !== "" ? Math.max(0, parseFloat(vatEl.value) / 100) : 0;

    const qs = new URLSearchParams();
    qs.set("cost_margin", costMargin.toFixed(2));
    if (customCostVal != null && !isNaN(customCostVal) && customCostVal > 0) {
      qs.set("custom_cost", customCostVal.toFixed(2));
      qs.set("cost_assumed", "0");
    }
    if (!isNaN(commRate)) qs.set("commission_rate", commRate.toFixed(4));
    if (!isNaN(shipCost)) qs.set("shipping_cost", shipCost.toFixed(2));
    if (!isNaN(retRate)) qs.set("return_rate", retRate.toFixed(4));
    if (!isNaN(vatRate)) qs.set("vat_rate", vatRate.toFixed(4));
    return qs.toString();
  }

  /* ── Auth & Workspace State ────────────────────────────────────────────── */
  async function refreshAuthStatus() {
    const data = await fetchJSON("/api/auth/me");
    if (!data) return null;

    const uploadPill = el("upload-auth-pill");
    const navPill = el("nav-auth-pill");
    const logoutBtn = el("logout-btn");
    const uploadLogoutBtn = el("upload-logout-btn");
    const navLoginBtn = el("nav-login-btn");
    const resetSampleBtn = el("reset-sample-btn");

    if (data.authenticated && data.user) {
      const label = `Hesap: ${data.user.name}`;
      if (uploadPill) { uploadPill.textContent = label; uploadPill.classList.add("logged-in"); }
      if (navPill) { navPill.textContent = label; navPill.classList.add("logged-in"); }
      if (logoutBtn) logoutBtn.classList.remove("hidden");
      if (uploadLogoutBtn) uploadLogoutBtn.classList.remove("hidden");
      if (navLoginBtn) navLoginBtn.classList.add("hidden");
    } else {
      const label = "Misafir Oturumu";
      if (uploadPill) { uploadPill.textContent = label; uploadPill.classList.remove("logged-in"); }
      if (navPill) { navPill.textContent = label; navPill.classList.remove("logged-in"); }
      if (logoutBtn) logoutBtn.classList.add("hidden");
      if (uploadLogoutBtn) uploadLogoutBtn.classList.add("hidden");
      if (navLoginBtn) navLoginBtn.classList.remove("hidden");
    }

    if (resetSampleBtn) {
      if (data.has_custom_data) resetSampleBtn.classList.remove("hidden");
      else resetSampleBtn.classList.add("hidden");
    }
    return data;
  }

  /* ── Load Monthly Summary & 3 Action Buckets ───────────────────────────── */
  async function loadDashboardData() {
    const qs = getGlobalEconomicsQuery();
    const recs = await fetchJSON(`/api/recommendations?${qs}`);

    if (recs && recs.groups) {
      if (recs.currency_symbol) {
        activeCurrency = recs.currency_symbol;
        const cSel = el("dashboard-currency-select");
        if (cSel) cSel.value = activeCurrency;
        updateCurrencySymbols();
      }
      setText("db-name", recs.dataset_name || "Aktif Veri Seti");
      setText("kpi-current-monthly-rev", `${fmt_currency(recs.current_monthly_revenue)} / ay`);
      setText("kpi-target-monthly-rev", `${fmt_currency(recs.target_monthly_revenue)} / ay`);

      currentRecommendations = recs;
      renderMonthlyBreakdown(recs.monthly_breakdown || []);
      renderBuckets();
    }
    await refreshAuthStatus();
  }

  function renderMonthlyBreakdown(rows) {
    const tbody = el("portfolio-monthly-tbody");
    if (!tbody) return;
    if (!rows || rows.length === 0) {
      tbody.innerHTML = '<tr><td colspan="4" class="text-center">Aylık veri bulunamadı</td></tr>';
      return;
    }
    tbody.innerHTML = rows.map(r => {
      const diff = (r.target_revenue || 0) - (r.current_revenue || 0);
      const diffSign = diff > 0 ? "+" : "";
      const diffColor = diff > 0 ? "var(--teal)" : (diff < 0 ? "var(--red)" : "var(--text-muted)");
      return `
        <tr>
          <td><strong>${escHtml(r.month)}</strong></td>
          <td>${fmt_price(r.current_revenue)}</td>
          <td><strong>${fmt_price(r.target_revenue)}</strong></td>
          <td style="color:${diffColor};font-weight:700;">${diffSign}${fmt_price(diff)}</td>
        </tr>`;
    }).join("");
  }

  function renderBuckets() {
    if (!currentRecommendations || !currentRecommendations.groups) return;
    const query = (el("product-search-input")?.value || "").trim().toLowerCase();

    const metaMap = {
      hold: { listId: "list-hold", countId: "count-hold", badgeClass: "delta-hold", label: "Sabit" },
      decrease: { listId: "list-decrease", countId: "count-decrease", badgeClass: "delta-decrease", label: "Azalt" },
      increase: { listId: "list-increase", countId: "count-increase", badgeClass: "delta-increase", label: "Artır" },
    };

    ["hold", "decrease", "increase"].forEach(key => {
      const cfg = metaMap[key];
      const allItems = currentRecommendations.groups[key] || [];
      const items = query
        ? allItems.filter(item => item.product.toLowerCase().includes(query))
        : allItems;

      setText(cfg.countId, String(items.length));
      const container = el(cfg.listId);
      if (!container) return;

      if (items.length === 0) {
        container.innerHTML = `<div class="bucket-empty">Bu kategoride ürün bulunamadı.</div>`;
        return;
      }

      container.innerHTML = items.map(item => {
        return `
          <button type="button" class="bucket-item" data-product="${escHtml(item.product)}">
            <div class="bucket-item-top">
              <span class="bucket-item-name">${escHtml(item.product)}</span>
              <span class="bucket-item-delta ${cfg.badgeClass}">${cfg.label}</span>
            </div>
            <div class="bucket-item-meta">
              <span>Fiyat: <strong>${fmt_price(item.current_avg_price)}</strong> → <strong>${fmt_price(item.recommended_price)}</strong></span>
              <span>Aylık: <strong>${fmt_currency(item.current_monthly_revenue)}</strong> → <strong>${fmt_currency(item.target_monthly_revenue)}</strong></span>
            </div>
          </button>`;
      }).join("");

      container.querySelectorAll(".bucket-item").forEach(btn => {
        btn.addEventListener("click", () => {
          const prod = btn.getAttribute("data-product");
          if (prod) openProductModal(prod, true);
        });
      });
    });
  }

  /* ── Product Detail Modal ──────────────────────────────────────────────── */
  function setModalTab(tab) {
    const sumBtn = el("pm-tab-summary");
    const chartBtn = el("pm-tab-charts");
    const sumPanel = el("pm-panel-summary");
    const chartPanel = el("pm-panel-charts");
    if (tab === "charts") {
      sumBtn.classList.remove("active");
      chartBtn.classList.add("active");
      sumPanel.classList.add("hidden");
      chartPanel.classList.remove("hidden");
      if (activeModalOpt) renderModalChart(activeModalOpt);
    } else {
      chartBtn.classList.remove("active");
      sumBtn.classList.add("active");
      chartPanel.classList.add("hidden");
      sumPanel.classList.remove("hidden");
    }
  }

  async function openProductModal(productName, syncFromGlobal = false) {
    activeModalProduct = productName;
    const modal = el("product-modal");
    if (modal) modal.classList.remove("hidden");

    if (syncFromGlobal) {
      setModalTab("summary");
      if (el("pm-custom-cost")) el("pm-custom-cost").value = "";
      if (el("pm-commission")) el("pm-commission").value = el("commission-input")?.value || "0";
      if (el("pm-shipping")) el("pm-shipping").value = el("shipping-input")?.value || "0";
      if (el("pm-return")) el("pm-return").value = el("return-input")?.value || "0";
      if (el("pm-vat")) el("pm-vat").value = el("vat-input")?.value || "0";
    }

    setText("pm-title", productName);
    setText("pm-subtitle", "Analiz verileri yükleniyor…");

    const qs = getModalEconomicsQuery();
    const optData = await fetchJSON(`/api/optimize?product=${encodeURIComponent(productName)}&${qs}`);

    if (!optData || optData.error) {
      setText("pm-subtitle", optData?.error || "Ürün analizi yüklenemedi.");
      return;
    }

    activeModalOpt = optData;

    const actionBadge = el("pm-action-badge");
    const actionLabels = {
      hold: "Fiyatı Sabit Tutulmalı",
      decrease: "Fiyatı Azaltılmalı",
      increase: "Fiyatı Artırılmalı",
    };
    if (actionBadge) {
      actionBadge.className = `action-pill ${optData.recommended_action || "hold"}`;
      actionBadge.textContent = actionLabels[optData.recommended_action] || "Analiz";
    }

    setText("pm-subtitle", optData.action_reason || optData.methodology_note);

    // Alerts
    const costAlert = el("pm-cost-alert");
    const lossAlert = el("pm-loss-alert");
    if (costAlert) {
      if (optData.cost_is_assumed) costAlert.classList.remove("hidden");
      else costAlert.classList.add("hidden");
    }
    if (lossAlert) {
      if (optData.loss_warning) lossAlert.classList.remove("hidden");
      else lossAlert.classList.add("hidden");
    }

    // Core 4 Cards: Min / Max / Current Avg / Optimal Price Range
    setText("pm-min-price", fmt_price(optData.min_observed_price));
    setText("pm-max-price", fmt_price(optData.max_observed_price));
    setText("pm-avg-price", fmt_price(optData.current_avg_price));
    setText("pm-obs-count", `${optData.observation_count || 0} işlem gözlemi`);

    const rng = optData.optimal_price_range || {};
    setText("pm-suitable-range", `${fmt_price(rng.min)} – ${fmt_price(rng.max)}`);
    setText("pm-recommended-target", `Önerilen Hedef Fiyat: ${fmt_price(optData.recommended_price)}`);

    // Monthly & Break-even Details Grid
    setText("pm-current-monthly-rev", `${fmt_price(optData.current_monthly_revenue)} / ay`);
    setText("pm-target-monthly-rev", `${fmt_price(optData.target_monthly_revenue)} / ay`);
    setText(
      "pm-breakeven",
      optData.break_even_price != null ? fmt_price(optData.break_even_price) : "Kesinti Sınırı Aşıldı"
    );
    setText(
      "pm-volume-rev",
      `${(optData.total_units_sold || 0).toLocaleString("tr-TR")} adet / ${fmt_currency(optData.total_product_revenue)}`
    );

    // Month-by-month table inside modal
    const mTbody = el("pm-monthly-tbody");
    const mRows = optData.monthly_breakdown || [];
    if (mTbody) {
      if (mRows.length === 0) {
        mTbody.innerHTML = '<tr><td colspan="3" class="text-center">Aylık kayıt yok</td></tr>';
      } else {
        mTbody.innerHTML = mRows.map(r => `
          <tr>
            <td><strong>${escHtml(r.month)}</strong></td>
            <td>${fmt_price(r.current_revenue)}</td>
            <td style="color:var(--teal);font-weight:700;">${fmt_price(r.target_revenue)}</td>
          </tr>`).join("");
      }
    }

    // Prepare slider for Tab 2
    const slider = el("price-slider");
    if (slider) {
      const pAvg = optData.current_avg_price;
      const pRec = optData.recommended_price || pAvg;
      const minP = Math.max(0.5, Math.min(optData.min_observed_price || pAvg * 0.4, pAvg * 0.3));
      const maxP = Math.max(optData.max_observed_price * 1.4, pRec * 1.35, pAvg * 2.0);
      slider.min = minP.toFixed(2);
      slider.max = maxP.toFixed(2);
      slider.step = Math.max(0.1, (maxP - minP) / 100).toFixed(2);
      slider.value = pRec.toFixed(2);
      setText("sim-slider-min", fmt_price(minP));
      setText("sim-slider-max", fmt_price(maxP));
      setText("sim-price-display", fmt_price(pRec));
      runLiveSimulation(pRec, productName);
    }

    if (!el("pm-panel-charts").classList.contains("hidden")) {
      renderModalChart(optData);
    }
  }

  function renderModalChart(optData) {
    if (!optData || !optData.curve_data || optData.curve_data.length === 0) return;
    const cP = optData.curve_data.map(d => d.price);
    const cR = optData.curve_data.map(d => d.revenue);
    const cPi = optData.curve_data.map(d => d.profit);

    Plotly.newPlot("pm-plot-revenue", [
      { x: cP, y: cR, mode: "lines", name: "Brüt Ciro R(P)", line: { color: "#7C3AED", width: 2.5 } },
      { x: cP, y: cPi, mode: "lines", name: "Net Kâr Π(P)", line: { color: "#0D9488", width: 2.5, dash: "dot" } },
    ], {
      paper_bgcolor: "#FFFFFF",
      plot_bgcolor: "#F8FAFC",
      font: { family: "Inter, sans-serif", color: "#475569", size: 11 },
      margin: { l: 55, r: 20, t: 15, b: 38 },
      legend: { orientation: "h", y: -0.25, x: 0.02 },
      xaxis: { title: `Fiyat (${activeCurrency})`, gridcolor: "#E2E8F0" },
      yaxis: { title: activeCurrency, gridcolor: "#E2E8F0", zeroline: true, zerolinecolor: "#DC2626" },
      shapes: [
        {
          type: "line",
          x0: optData.recommended_price,
          x1: optData.recommended_price,
          y0: 0, y1: 1, yref: "paper",
          line: { color: "#0D9488", width: 2, dash: "dash" }
        }
      ]
    }, { responsive: true, displayModeBar: false });
  }

  async function runLiveSimulation(price, product) {
    const qs = getModalEconomicsQuery();
    const data = await fetchJSON(
      `/api/simulate?price=${encodeURIComponent(price)}&product=${encodeURIComponent(product)}&${qs}`
    );
    if (!data || data.error) return;

    setText("sim-qty", fmt_num(data.estimated_quantity, 1));
    setText("sim-rev", fmt_currency(data.estimated_revenue));

    const profitEl = el("sim-profit");
    if (profitEl) {
      profitEl.textContent = fmt_currency(data.estimated_profit);
      profitEl.style.color = data.estimated_profit <= 0 ? "var(--red)" : "var(--teal)";
    }

    const uProfitEl = el("sim-unit-profit");
    if (uProfitEl) {
      uProfitEl.textContent = fmt_price(data.estimated_unit_profit);
      uProfitEl.style.color = data.estimated_unit_profit <= 0 ? "var(--red)" : "var(--teal)";
    }
  }

  /* ── Upload Handling ───────────────────────────────────────────────────── */
  function setupUpload() {
    const dropZone = el("drop-zone");
    const fileInput = el("file-input");
    const fileList = el("file-list");
    const actions = el("upload-actions");
    const analyseBtn = el("analyse-btn");
    const clearBtn = el("clear-btn");
    const uploadError = el("upload-error");
    const curSelect = el("currency-select");
    const sampleBtn = el("load-sample-btn");

    function showError(msg) {
      uploadError.textContent = msg;
      uploadError.classList.remove("hidden");
    }

    function renderFileList() {
      if (uploadedFiles.length === 0) {
        fileList.innerHTML = "";
        actions.style.display = "none";
        analyseBtn.disabled = true;
        return;
      }
      actions.style.display = "flex";
      analyseBtn.disabled = false;
      uploadError.classList.add("hidden");
      fileList.innerHTML = uploadedFiles.map((f, idx) => `
        <div class="file-item">
          <span class="file-item-icon">${f.name.endsWith(".csv") ? "📄" : "📊"}</span>
          <span class="file-item-name">${escHtml(f.name)}</span>
          <span class="file-item-size">${fmt_size(f.size)}</span>
          <button class="file-item-remove" data-idx="${idx}" type="button">✕</button>
        </div>
      `).join("");

      fileList.querySelectorAll(".file-item-remove").forEach(btn => {
        btn.addEventListener("click", e => {
          e.stopPropagation();
          uploadedFiles.splice(parseInt(btn.dataset.idx, 10), 1);
          renderFileList();
        });
      });
    }

    function addFiles(newFiles) {
      const validExts = [".csv", ".xlsx", ".xls"];
      Array.from(newFiles).forEach(f => {
        const ext = "." + f.name.split(".").pop().toLowerCase();
        if (!validExts.includes(ext)) {
          showError(`Desteklenmeyen dosya: ${f.name}`);
          return;
        }
        if (uploadedFiles.length >= 10) {
          showError("En fazla 10 dosya yüklenebilir.");
          return;
        }
        if (!uploadedFiles.some(x => x.name === f.name && x.size === f.size)) {
          uploadedFiles.push(f);
        }
      });
      renderFileList();
    }

    if (dropZone) {
      ["dragenter", "dragover"].forEach(evt => {
        dropZone.addEventListener(evt, e => { e.preventDefault(); dropZone.classList.add("drag-over"); });
      });
      ["dragleave", "drop"].forEach(evt => {
        dropZone.addEventListener(evt, e => { e.preventDefault(); dropZone.classList.remove("drag-over"); });
      });
      dropZone.addEventListener("drop", e => {
        if (e.dataTransfer?.files) addFiles(e.dataTransfer.files);
      });
    }

    if (fileInput) {
      fileInput.addEventListener("change", e => {
        if (e.target.files) { addFiles(e.target.files); fileInput.value = ""; }
      });
    }

    if (clearBtn) {
      clearBtn.addEventListener("click", () => { uploadedFiles = []; renderFileList(); });
    }

    if (analyseBtn) {
      analyseBtn.addEventListener("click", async () => {
        if (uploadedFiles.length === 0) return;
        const overlay = el("processing-overlay");
        const bar = el("processing-bar");
        const step = el("processing-step");
        overlay.classList.remove("hidden");
        bar.style.width = "35%";
        step.textContent = "Dosya okunuyor ve aylık cirolar hesaplanıyor…";

        const formData = new FormData();
        uploadedFiles.forEach(f => formData.append("files", f));
        formData.append("currency", curSelect ? curSelect.value : "₺");

        try {
          const res = await fetch("/api/upload", { method: "POST", body: formData });
          const result = await res.json();
          if (!res.ok || result.error) throw new Error(result.error || "Yükleme başarısız.");

          bar.style.width = "100%";
          activeCurrency = result.currency_symbol || "₺";
          updateCurrencySymbols();
          await loadDashboardData();
          overlay.classList.add("hidden");
          showScreen("dashboard");
        } catch (err) {
          overlay.classList.add("hidden");
          showError(err.message || "Dosya işlenemedi.");
        }
      });
    }

    if (sampleBtn) {
      sampleBtn.addEventListener("click", async () => {
        showScreen("dashboard");
        await loadDashboardData();
      });
    }
  }

  /* ── Auth Screen & Interactions ────────────────────────────────────────── */
  function setupAuthAndInteractions() {
    const tabLogin = el("screen-tab-login");
    const tabReg = el("screen-tab-register");
    const nameWrap = el("screen-auth-name-wrap");
    const submitBtn = el("screen-auth-submit");
    const authForm = el("screen-auth-form");
    const authErr = el("screen-auth-error");

    function setMode(mode) {
      authMode = mode;
      if (authErr) authErr.classList.add("hidden");
      if (mode === "register") {
        tabReg.classList.add("active");
        tabLogin.classList.remove("active");
        nameWrap.classList.remove("hidden");
        submitBtn.textContent = "Kayıt Ol ve Devam Et";
      } else {
        tabLogin.classList.add("active");
        tabReg.classList.remove("active");
        nameWrap.classList.add("hidden");
        submitBtn.textContent = "Giriş Yap";
      }
    }

    if (tabLogin) tabLogin.addEventListener("click", () => setMode("login"));
    if (tabReg) tabReg.addEventListener("click", () => setMode("register"));

    if (authForm) {
      authForm.addEventListener("submit", async e => {
        e.preventDefault();
        if (authErr) authErr.classList.add("hidden");
        const endpoint = authMode === "register" ? "/api/auth/register" : "/api/auth/login";
        const payload = {
          email: el("screen-auth-email").value.trim(),
          password: el("screen-auth-password").value,
        };
        if (authMode === "register") payload.name = el("screen-auth-name").value.trim();

        try {
          const res = await fetch(endpoint, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify(payload),
          });
          const data = await res.json();
          if (!res.ok || data.error) throw new Error(data.error || "Giriş başarısız.");
          authForm.reset();

          const status = await refreshAuthStatus();
          if (status && status.has_custom_data) {
            showScreen("dashboard");
            await loadDashboardData();
          } else {
            showScreen("upload-screen");
          }
        } catch (err) {
          if (authErr) { authErr.textContent = err.message; authErr.classList.remove("hidden"); }
        }
      });
    }

    const guestBtn = el("guest-explore-btn");
    if (guestBtn) {
      guestBtn.addEventListener("click", async () => {
        showScreen("dashboard");
        await loadDashboardData();
      });
    }

    const navLoginBtn = el("nav-login-btn");
    if (navLoginBtn) {
      navLoginBtn.addEventListener("click", () => showScreen("auth-screen"));
    }

    async function handleLogout() {
      await fetchJSON("/api/auth/logout", { method: "POST" });
      await refreshAuthStatus();
      showScreen("auth-screen");
    }
    if (el("logout-btn")) el("logout-btn").addEventListener("click", handleLogout);
    if (el("upload-logout-btn")) el("upload-logout-btn").addEventListener("click", handleLogout);

    if (el("new-analysis-btn")) el("new-analysis-btn").addEventListener("click", () => showScreen("upload-screen"));
    if (el("upload-back-dash-btn")) {
      el("upload-back-dash-btn").addEventListener("click", async () => {
        showScreen("dashboard");
        await loadDashboardData();
      });
    }

    if (el("reset-sample-btn")) {
      el("reset-sample-btn").addEventListener("click", async () => {
        const res = await fetchJSON("/api/reset_sample", { method: "POST" });
        if (res && res.success) await loadDashboardData();
      });
    }

    const searchInput = el("product-search-input");
    if (searchInput) searchInput.addEventListener("input", renderBuckets);

    const toggleMonthlyBtn = el("toggle-monthly-btn");
    const monthlyPanel = el("monthly-breakdown-panel");
    if (toggleMonthlyBtn && monthlyPanel) {
      toggleMonthlyBtn.addEventListener("click", () => monthlyPanel.classList.toggle("hidden"));
    }

    const toggleCostBtn = el("toggle-global-costs-btn");
    const globalCostPanel = el("global-costs-panel");
    if (toggleCostBtn && globalCostPanel) {
      toggleCostBtn.addEventListener("click", () => globalCostPanel.classList.toggle("hidden"));
    }

    ["global-margin-input", "commission-input", "shipping-input", "return-input", "vat-input"].forEach(id => {
      const inp = el(id);
      if (inp) {
        const refresh = () => {
          clearTimeout(globalCostDebounce);
          globalCostDebounce = setTimeout(loadDashboardData, 250);
        };
        inp.addEventListener("input", refresh);
        inp.addEventListener("change", refresh);
      }
    });

    const presetBtn = el("apply-tr-marketplace-preset");
    if (presetBtn) {
      presetBtn.addEventListener("click", () => {
        if (el("commission-input")) el("commission-input").value = "18";
        if (el("shipping-input")) el("shipping-input").value = "45";
        if (el("return-input")) el("return-input").value = "5";
        if (el("vat-input")) el("vat-input").value = "20";
        loadDashboardData();
      });
    }

    const curSel = el("dashboard-currency-select");
    if (curSel) {
      curSel.addEventListener("change", () => {
        activeCurrency = curSel.value;
        updateCurrencySymbols();
        loadDashboardData();
      });
    }

    const prodModal = el("product-modal");
    if (el("close-product-modal-btn")) el("close-product-modal-btn").addEventListener("click", () => prodModal.classList.add("hidden"));
    if (prodModal) prodModal.addEventListener("click", e => { if (e.target === prodModal) prodModal.classList.add("hidden"); });
    if (el("pm-tab-summary")) el("pm-tab-summary").addEventListener("click", () => setModalTab("summary"));
    if (el("pm-tab-charts")) el("pm-tab-charts").addEventListener("click", () => setModalTab("charts"));
    if (el("pm-recalc-btn")) {
      el("pm-recalc-btn").addEventListener("click", () => {
        if (activeModalProduct) openProductModal(activeModalProduct, false);
      });
    }

    const slider = el("price-slider");
    if (slider) {
      slider.addEventListener("input", () => {
        const p = parseFloat(slider.value);
        setText("sim-price-display", fmt_price(p));
        clearTimeout(simDebounce);
        simDebounce = setTimeout(() => {
          if (activeModalProduct) runLiveSimulation(p, activeModalProduct);
        }, 120);
      });
    }

    const methModal = el("methodology-modal");
    if (el("open-methodology-btn")) el("open-methodology-btn").addEventListener("click", () => methModal.classList.remove("hidden"));
    if (el("close-methodology-btn")) el("close-methodology-btn").addEventListener("click", () => methModal.classList.add("hidden"));
    if (methModal) methModal.addEventListener("click", e => { if (e.target === methModal) methModal.classList.add("hidden"); });
  }

  /* ── Initialization ────────────────────────────────────────────────────── */
  document.addEventListener("DOMContentLoaded", async () => {
    setupUpload();
    setupAuthAndInteractions();
    updateCurrencySymbols();

    const auth = await refreshAuthStatus();
    if (auth && auth.authenticated) {
      if (auth.has_custom_data) {
        showScreen("dashboard");
        await loadDashboardData();
      } else {
        showScreen("upload-screen");
      }
    } else {
      showScreen("auth-screen");
    }
  });
})();
