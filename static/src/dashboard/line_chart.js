/** @odoo-module **/

import { Component, onMounted, onPatched, onWillUnmount, useRef } from "@odoo/owl";

/**
 * Thin Chart.js line chart (Chart.js is loaded by the parent via web.chartjs_lib).
 * - 2px lines, no resting markers, 8px hover markers, recessive grid, one y-axis.
 * - Crosshair + index tooltip on hover.
 * - With 2+ series: legend on, plus a direct label (name and last value, in text ink)
 *   at the end of each line, so identity never depends on colour alone.
 */
export class IlriLineChart extends Component {
    static template = "ilri_event_voucher.LineChart";
    static props = {
        labels: Array,
        series: Array, // [{label, data, color, dash?}]
        ink: Object, // {text, muted, grid, surface, font}
        ariaLabel: String,
        height: { type: Number, optional: true },
    };

    setup() {
        this.canvasRef = useRef("canvas");
        onMounted(() => this.renderChart());
        onPatched(() => this.updateChart());
        onWillUnmount(() => this.chart?.destroy());
    }

    get multi() {
        return this.props.series.length > 1;
    }

    datasets() {
        return this.props.series.map((s) => ({
            label: s.label,
            data: s.data,
            borderColor: s.color,
            backgroundColor: s.color,
            borderWidth: 2,
            borderDash: s.dash || [],
            pointRadius: 0,
            pointHoverRadius: 4,
            pointHoverBorderWidth: 2,
            pointHoverBorderColor: this.props.ink.surface,
            tension: 0,
            stepped: false,
        }));
    }

    renderChart() {
        const ink = this.props.ink;
        const multi = this.multi;
        const crosshair = {
            id: "ilriCrosshair",
            afterDatasetsDraw(chart) {
                const active = chart.tooltip?.getActiveElements?.() || [];
                if (!active.length) {
                    return;
                }
                const { ctx, chartArea } = chart;
                const x = active[0].element.x;
                ctx.save();
                ctx.strokeStyle = ink.muted;
                ctx.lineWidth = 1;
                ctx.setLineDash([3, 3]);
                ctx.beginPath();
                ctx.moveTo(x, chartArea.top);
                ctx.lineTo(x, chartArea.bottom);
                ctx.stroke();
                ctx.restore();
            },
        };
        const endLabels = {
            id: "ilriEndLabels",
            afterDatasetsDraw(chart) {
                if (!multi) {
                    return;
                }
                const { ctx } = chart;
                ctx.save();
                ctx.font = `12px ${ink.font || "sans-serif"}`;
                ctx.fillStyle = ink.text;
                ctx.textBaseline = "middle";
                const placed = [];
                chart.data.datasets.forEach((dataset, i) => {
                    const points = chart.getDatasetMeta(i).data;
                    if (!points.length) {
                        return;
                    }
                    const last = points[points.length - 1];
                    let y = last.y;
                    // nudge apart labels that would overlap
                    for (const other of placed) {
                        if (Math.abs(other - y) < 14) {
                            y = other + (y >= other ? 14 : -14);
                        }
                    }
                    placed.push(y);
                    const value = dataset.data[dataset.data.length - 1];
                    ctx.fillText(`${dataset.label} ${value}`, last.x + 8, y);
                });
                ctx.restore();
            },
        };
        this.chart = new window.Chart(this.canvasRef.el, {
            type: "line",
            data: { labels: this.props.labels, datasets: this.datasets() },
            plugins: [crosshair, endLabels],
            options: {
                responsive: true,
                maintainAspectRatio: false,
                animation: false,
                interaction: { mode: "index", intersect: false },
                layout: { padding: { right: multi ? 84 : 8, top: 8 } },
                plugins: {
                    legend: {
                        display: multi,
                        position: "top",
                        align: "start",
                        labels: {
                            color: ink.text,
                            boxWidth: 16,
                            boxHeight: 2,
                            usePointStyle: false,
                            font: { family: ink.font },
                        },
                    },
                    tooltip: {
                        mode: "index",
                        intersect: false,
                        backgroundColor: ink.text,
                        titleColor: ink.surface,
                        bodyColor: ink.surface,
                        cornerRadius: 4,
                    },
                },
                scales: {
                    x: {
                        grid: { display: false },
                        border: { color: ink.grid },
                        ticks: { color: ink.muted, maxRotation: 0, autoSkip: true, maxTicksLimit: 10, font: { family: ink.mono } },
                    },
                    y: {
                        beginAtZero: true,
                        grid: { color: ink.grid },
                        border: { display: false },
                        ticks: { color: ink.muted, precision: 0, maxTicksLimit: 6, font: { family: ink.mono } },
                    },
                },
            },
        });
    }

    updateChart() {
        if (!this.chart) {
            return;
        }
        // the series count can change (Both / Meals / Drinks): rebuild so legend and labels follow
        this.chart.destroy();
        this.renderChart();
    }
}
