const chartHover = {};
const chartHidden = {};

const chartLabels = {
    supply_tank_level: "Supply tank",
    roof_tank_level: "Roof tank",
    soil_moisture: "Soil moisture"
};

const chartSeries = {
    "water-chart": ["supply_tank_level", "roof_tank_level"],
    "soil-chart": ["soil_moisture"]
};

function hideChartTooltip(id) {
    const tip = el(id + "-tooltip");
    if (tip) tip.style.display = "none";
}

function drawChartHover(id, ctx, fields, left, top, right,
                        bottom, first, duration, view) {

    if (!chartHover[id] || !records.length || !fields.length) {
        hideChartTooltip(id);
        return;
    }

    const target = chartHover[id];
    let nearest = records[0];

    for (const row of records) {
        if (Math.abs(Date.parse(row.timestamp) - target) <
            Math.abs(Date.parse(nearest.timestamp) - target)) {
            nearest = row;
        }
    }

    const x = left +
        (Date.parse(nearest.timestamp) - first) /
        duration * (right - left);

    ctx.save();
    ctx.strokeStyle = "#94a3b8";
    ctx.lineWidth = 1;
    ctx.setLineDash([4, 4]);
    ctx.beginPath();
    ctx.moveTo(x, top);
    ctx.lineTo(x, bottom);
    ctx.stroke();
    ctx.setLineDash([]);

    const lines = [
        formatTime(nearest.timestamp),
        view === "smoothed" ? "Smoothed readings" : "Raw readings"
    ];

    for (const field of fields) {

        const value = nearest[view]?.[field.key];

        lines.push(
            chartLabels[field.key] + ": " + formatPercentage(value)
        );

        if (!isPercentage(value)) continue;

        const y = bottom - value / 100 * (bottom - top);

        ctx.beginPath();
        ctx.arc(x, y, 5, 0, Math.PI * 2);
        ctx.fillStyle = field.color;
        ctx.fill();
        ctx.strokeStyle = "#fff";
        ctx.lineWidth = 2;
        ctx.stroke();
    }

    ctx.restore();

    const tip = el(id + "-tooltip");

    tip.textContent = lines.join("\n");
    tip.style.display = "block";

    const rect = el(id).getBoundingClientRect();

    const screenX = rect.left +
        x / Math.max(rect.width, 220) * rect.width;

    tip.style.left = Math.max(8, Math.min(
        screenX + 12,
        window.innerWidth - tip.offsetWidth - 8
    )) + "px";

    tip.style.top = Math.max(8, Math.min(
        rect.top + 18,
        window.innerHeight - tip.offsetHeight - 8
    )) + "px";
}

function installChartInteractions() {

    for (const id of Object.keys(chartSeries)) {

        const canvas = el(id);

        chartHidden[id] = new Set();
        canvas.style.cursor = "crosshair";

        const tip = document.createElement("div");
        tip.id = id + "-tooltip";

        Object.assign(tip.style, {
            display: "none",
            position: "fixed",
            zIndex: "1000",
            pointerEvents: "none",
            background: "#112c3d",
            color: "#ffffff",
            padding: "12px 16px",
            borderRadius: "10px",
            fontSize: "13px",
            lineHeight: "1.7",
            whiteSpace: "pre-line",
            boxShadow: "0 6px 20px rgba(0,0,0,.18)"
        });

        document.body.appendChild(tip);

        function selectPoint(event) {

            if (!records.length) return;

            const rect = canvas.getBoundingClientRect();
            const width = Math.max(rect.width, 220);

            const x = (event.clientX - rect.left) /
                rect.width * width;

            const y = (event.clientY - rect.top) /
                rect.height * 270;

            if (x < 42 || x > width - 20 || y < 16 || y > 230) {
                clearHover();
                return;
            }

            const first = Date.parse(records[0].timestamp);
            const last = Date.parse(
                records[records.length - 1].timestamp
            );

            chartHover[id] = first +
                (x - 42) / (width - 62) *
                Math.max(last - first, 1);

            drawCharts();
        }

        function clearHover() {
            delete chartHover[id];
            hideChartTooltip(id);
            drawCharts();
        }

        canvas.addEventListener("pointermove", event => {
            if (event.pointerType !== "touch") {
                selectPoint(event);
            }
        });

        canvas.addEventListener("pointerdown", selectPoint);

        canvas.addEventListener("pointerleave", event => {
            if (event.pointerType !== "touch") {
                clearHover();
            }
        });

        canvas.addEventListener("pointercancel", clearHover);

        window.addEventListener("scroll", () => {
            if (chartHover[id]) clearHover();
        }, {passive: true});

        const legend = canvas.parentElement.querySelector(".legend");

        if (!legend) continue;

        legend.querySelectorAll("span").forEach((item, index) => {

            const key = chartSeries[id][index];

            if (!key) return;

            const button = document.createElement("button");

            button.type = "button";
            button.innerHTML = item.innerHTML;

            Object.assign(button.style, {
                padding: "6px 10px",
                border: "1px solid #e2e8f0",
                borderRadius: "8px",
                background: "white",
                cursor: "pointer",
                color: "#153344"
            });

            button.setAttribute("aria-pressed", "true");
            button.title = "Show or hide " + chartLabels[key];

            button.addEventListener("click", () => {

                const hidden = chartHidden[id];

                if (hidden.has(key)) hidden.delete(key);
                else hidden.add(key);

                button.style.opacity = hidden.has(key) ? ".4" : "1";

                button.style.textDecoration =
                    hidden.has(key) ? "line-through" : "none";

                button.setAttribute(
                    "aria-pressed", String(!hidden.has(key))
                );

                drawCharts();
            });

            item.replaceWith(button);
        });
    }
}
