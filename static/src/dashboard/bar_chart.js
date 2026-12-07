/** @odoo-module **/

import { Component, onMounted, onPatched, onWillUnmount, useRef } from "@odoo/owl";

/**
 * Single-series Chart.js bar chart with each bar's value written on top of it.
 * Bars are 4px-rounded at the data end, anchored to the baseline; one y-axis.
 */
export class IlriBarChart extends Component {
    static template = "ilri_event_voucher.BarChart";
    static props = {
        labels: Array, // strings, or arrays of strings for two-line labels
        values: Array,
        tooltips: { type: Array, optional: true }, // extra tooltip line per bar
        color: String,
        ink: Object,
        ariaLabel: String,
        height: { type: Number, optional: true },
    };

    setup() {
        this.canvasRef = useRef("canvas");
        onMounted(() => this.renderChart());
        onPatched(() => {
            this.chart?.destroy();
            this.renderChart();
        });
        onWillUnmount(() => this.chart?.destroy());
    }

    renderChart() {
        const ink = this.props.ink;
        const tooltips = this.props.tooltips || [];
        const valueLabels = {
            id: "ilriValueLabels",
            afterDatasetsDraw(chart) {
                const { ctx } = chart;
                ctx.save();
                ctx.font = `600 12px ${ink.font || "sans-serif"}`;
                ctx.fillStyle = ink.text;
                ctx.textAlign = "center";
                ctx.textBaseline = "bottom";
                chart.getDatasetMeta(0).data.forEach((bar, i) => {
                    ctx.fillText(String(chart.data.datasets[0].data[i]), bar.x, bar.y - 4);
                });
                ctx.restore();
            },
        };
        this.chart = new window.Chart(this.canvasRef.el, {
            type: "bar",
            data: {
                labels: this.props.labels,
                datasets: [
                    {
                        data: this.props.values,
                        backgroundColor: this.props.color,
                        hoverBackgroundColor: ink.muted,
                        borderRadius: { topLeft: 4, topRight: 4 },
                        borderSkipped: "bottom",
                        maxBarThickness: 48,
                    },
                ],
            },
            plugins: [valueLabels],
            options: {
                responsive: true,
                maintainAspectRatio: false,
                animation: false,
                layout: { padding: { top: 22 } },
                plugins: {
                    legend: { display: false },
                    tooltip: {
                        backgroundColor: ink.text,
                        titleColor: ink.surface,
                        bodyColor: ink.surface,
                        cornerRadius: 4,
                        callbacks: {
                            title: (items) => {
                                const label = items[0].label;
                                return Array.isArray(label) ? label[0] : label;
                            },
                            afterBody: (items) => tooltips[items[0].dataIndex] || "",
                        },
                    },
                },
                scales: {
                    x: {
                        grid: { display: false },
                        border: { color: ink.grid },
                        ticks: { color: ink.muted, maxRotation: 0, autoSkip: true, font: { family: ink.mono } },
                    },
                    y: {
                        beginAtZero: true,
                        grace: "10%",
                        grid: { color: ink.grid },
                        border: { display: false },
                        ticks: { color: ink.muted, precision: 0, maxTicksLimit: 5, font: { family: ink.mono } },
                    },
                },
            },
        });
    }
}
