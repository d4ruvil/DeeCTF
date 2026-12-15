import * as echarts from "echarts/core";
import { LineChart } from "echarts/charts";
import {
  TitleComponent,
  TooltipComponent,
  GridComponent,
  DatasetComponent,
  TransformComponent,
  LegendComponent,
  ToolboxComponent,
  DataZoomComponent,
} from "echarts/components";
// Features like Universal Transition and Label Layout
import { LabelLayout, UniversalTransition } from "echarts/features";
// Import the Canvas renderer
// Note that introducing the CanvasRenderer or SVGRenderer is a required step
import { CanvasRenderer } from "echarts/renderers";

// Register the required components
echarts.use([
  LineChart,
  TitleComponent,
  TooltipComponent,
  GridComponent,
  DatasetComponent,
  TransformComponent,
  LegendComponent,
  ToolboxComponent,
  DataZoomComponent,
  LabelLayout,
  UniversalTransition,
  CanvasRenderer,
]);

export function embed(target, option) {
  let chart = echarts.init(target);

  // https://echarts.apache.org/en/api.html#echartsInstance.setOption
  // https://github.com/apache/echarts/issues/6202#issuecomment-315054637
  // https://stackoverflow.com/a/72211534
  // Presentation only: retain series data and interactions while applying mode tokens.
  const paint = () => {
    const styles = getComputedStyle(document.documentElement);
    const token = name => styles.getPropertyValue(name).trim();
    const text = token("--dee-text");
    const muted = token("--dee-muted");
    const accent = token("--dee-accent");
    const surface = token("--dee-surface");
    const border = token("--dee-border");
    const list = v => (v == null ? v : [].concat(v)); // echarts allows one object or an array
    const painted = {
      ...option,
      animation: false,
      backgroundColor: surface,
      textStyle: { fontFamily: token("--dee-font"), color: text },
      title: {
        ...option.title,
        textStyle: { color: text, fontSize: 18, fontWeight: 600 },
      },
      legend: { ...option.legend, textStyle: { color: muted } },
      tooltip: {
        ...option.tooltip,
        backgroundColor: surface,
        borderColor: border,
        textStyle: { color: text },
      },
      xAxis: list(option.xAxis)?.map(axis => ({
        ...axis,
        axisLabel: { color: muted },
        axisLine: { lineStyle: { color: border } },
        splitLine: { lineStyle: { color: border } },
      })),
      yAxis: list(option.yAxis)?.map(axis => ({
        ...axis,
        axisLabel: { color: muted },
        axisLine: { lineStyle: { color: border } },
        splitLine: { lineStyle: { color: border } },
      })),
      series: list(option.series)?.map((series, index) => ({
        ...series,
        itemStyle: { color: index === 0 ? accent : muted },
        areaStyle: series.areaStyle ? { color: accent, opacity: 0.08 } : undefined,
        label: { ...series.label, color: text },
        lineStyle: {
          color: index === 0 ? accent : muted,
          type: ["solid", "dashed", "dotted"][index % 3],
        },
        symbol: ["circle", "rect", "triangle", "diamond"][index % 4],
      })),
    };
    chart.setOption(painted, true);
  };
  paint();
  // Theme changes affect canvas pixels as well as CSS components.
  if (target.deeThemeObserver) target.deeThemeObserver.disconnect();
  target.deeThemeObserver = new MutationObserver(paint);
  target.deeThemeObserver.observe(document.documentElement, {
    attributes: true,
    attributeFilter: ["data-bs-theme"],
  });

  window.addEventListener("resize", () => {
    if (chart) {
      chart.resize();
    }
  });
}
