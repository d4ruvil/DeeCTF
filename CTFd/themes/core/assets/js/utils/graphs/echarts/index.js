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
  const chart = echarts.getInstanceByDom(target) || echarts.init(target);

  // The same canvas is used for standings and individual activity.
  const paint = () => {
    const styles = getComputedStyle(document.documentElement);
    const token = name => styles.getPropertyValue(name).trim();
    const text = token("--dee-text");
    const muted = token("--dee-muted");
    const accent = token("--dee-accent");
    const surface = token("--dee-surface");
    const border = token("--dee-border");
    const list = v => (v == null ? v : [].concat(v)); // echarts allows one object or an array
    const axisStyle = axis => ({
      ...axis,
      axisLabel: { ...axis.axisLabel, color: muted, hideOverlap: true },
      axisLine: { lineStyle: { color: border } },
      axisTick: { show: false },
      splitLine: { lineStyle: { color: border } },
    });
    const painted = {
      ...option,
      animation: false,
      backgroundColor: surface,
      textStyle: { fontFamily: token("--dee-font"), color: text },
      title: {
        ...option.title,
        left: 0,
        top: 0,
        textStyle: { color: text, fontSize: 16, fontWeight: 600 },
      },
      grid: { ...option.grid, left: 8, right: 16, top: 56, bottom: 84 },
      toolbox: {
        ...option.toolbox,
        top: 0,
        right: 0,
        itemSize: 18,
        itemGap: 18,
        iconStyle: { borderColor: muted },
        emphasis: { iconStyle: { borderColor: accent } },
      },
      dataZoom: list(option.dataZoom)?.map(zoom => ({
        ...zoom,
        top: "auto",
        bottom: 44,
        height: 20,
        backgroundColor: token("--dee-bg"),
        borderColor: border,
        fillerColor: accent + "20",
        handleStyle: { color: surface, borderColor: accent },
        moveHandleStyle: { color: muted },
        textStyle: { color: text },
        showDataShadow: false,
        brushStyle: { color: accent + "30" },
      })),
      legend: {
        ...option.legend,
        left: 0,
        right: 0,
        bottom: 0,
        itemWidth: 16,
        itemHeight: 8,
        itemGap: 16,
        pageTextStyle: { color: text },
        pageIconColor: accent,
        pageIconInactiveColor: muted,
        pageButtonItemGap: 12,
        pageIconSize: 18,
        tooltip: { show: true },
        inactiveColor: muted,
        textStyle: { color: text, width: 120, overflow: "truncate" },
      },
      tooltip: {
        ...option.tooltip,
        confine: true,
        axisPointer: {
          ...option.tooltip?.axisPointer,
          label: { backgroundColor: text, color: surface },
        },
        backgroundColor: surface,
        borderColor: border,
        textStyle: { color: text },
      },
      xAxis: list(option.xAxis)?.map(axisStyle),
      yAxis: list(option.yAxis)?.map(axisStyle),
      series: list(option.series)?.map((series, index) => ({
        ...series,
        z: index === 0 ? 4 : 2,
        emphasis: { focus: "series" },
        symbolSize: index === 0 ? 6 : 4,
        itemStyle: { color: index === 0 ? accent : index % 2 ? muted : text },
        areaStyle: series.areaStyle ? { color: accent, opacity: 0.08 } : undefined,
        label: { ...(series.label?.normal ?? series.label), color: text },
        labelLayout: { hideOverlap: true },
        lineStyle: {
          color: index === 0 ? accent : index % 2 ? muted : text,
          width: index === 0 ? 3 : 1.5,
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

  // Hidden profile tabs have no width until opened. Observe the actual card
  // and reuse its observer across scoreboard refreshes.
  if (!target.deeSizeObserver) {
    target.deeSizeObserver = new ResizeObserver(() => {
      if (target.clientWidth) chart.resize();
    });
    target.deeSizeObserver.observe(target);
  }
}
