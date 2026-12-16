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

  // Apply data only on refresh. Drop stale series when a bracket has fewer rows.
  chart.setOption(option, {
    notMerge: false,
    replaceMerge: ["series"],
    lazyUpdate: true,
  });

  // Replaying the original options on theme changes would also replay any
  // initial zoom range and legend selections. Merge only colour properties.
  const paint = () => {
    const styles = getComputedStyle(document.documentElement);
    const token = name => styles.getPropertyValue(name).trim();
    const text = token("--dee-text");
    const muted = token("--dee-muted");
    const accent = token("--dee-accent");
    const surface = token("--dee-surface");
    const border = token("--dee-border");
    const list = value => (value == null ? [] : [].concat(value));
    const axisColors = axis => ({
      axisLabel: { color: axis.axisLabel?.color ?? muted },
      axisLine: { lineStyle: { color: axis.axisLine?.lineStyle?.color ?? border } },
      splitLine: { lineStyle: { color: axis.splitLine?.lineStyle?.color ?? border } },
    });

    chart.setOption(
      {
        backgroundColor: surface,
        textStyle: { color: text },
        title: { textStyle: { color: text } },
        toolbox: {
          iconStyle: { borderColor: muted },
          emphasis: { iconStyle: { borderColor: accent } },
        },
        dataZoom: list(option.dataZoom).map(() => ({
          backgroundColor: token("--dee-bg"),
          borderColor: border,
          fillerColor: accent + "20",
          handleStyle: { color: surface, borderColor: accent },
          moveHandleStyle: { color: muted },
          textStyle: { color: text },
          brushStyle: { color: accent + "30" },
        })),
        legend: {
          pageTextStyle: { color: text },
          pageIconColor: accent,
          pageIconInactiveColor: muted,
          inactiveColor: muted,
          textStyle: { color: text },
        },
        tooltip: {
          axisPointer: { label: { backgroundColor: text, color: surface } },
          backgroundColor: surface,
          borderColor: border,
          textStyle: { color: text },
        },
        xAxis: list(option.xAxis).map(axisColors),
        yAxis: list(option.yAxis).map(axisColors),
        series: list(option.series).map((series, index) => {
          const color = index === 0 ? accent : index % 2 ? muted : text;
          return {
            itemStyle: { color },
            lineStyle: { color },
            label: { color: text },
            ...(series.areaStyle && { areaStyle: { color: accent + "14" } }),
          };
        }),
      },
      { notMerge: false },
    );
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
