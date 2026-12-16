import echarts from "echarts/dist/echarts.common";
import { colorHash } from "./styles";

const observers = new WeakMap();

function chartColors(option) {
  const styles = getComputedStyle(document.documentElement);
  const token = (name) => styles.getPropertyValue("--dee-" + name).trim();
  const text = token("text");
  const muted = token("muted");
  const accent = token("accent");
  const surface = token("surface");
  const border = token("border");
  const danger = token("danger-text");
  const zoomBackground = (color) => ({
    lineStyle: { color },
    areaStyle: { color },
  });
  const axis = {
    nameTextStyle: { color: text },
    axisLabel: { color: muted },
    axisLine: { lineStyle: { color: border } },
    splitLine: { lineStyle: { color: border } },
  };

  return {
    backgroundColor: surface,
    textStyle: { color: text },
    title: { textStyle: { color: text } },
    tooltip: {
      backgroundColor: surface,
      borderColor: border,
      textStyle: { color: text },
      axisPointer: {
        label: { backgroundColor: text, color: surface },
        lineStyle: { color: muted },
        crossStyle: { color: muted },
      },
    },
    toolbox: {
      iconStyle: { borderColor: muted },
      emphasis: { iconStyle: { borderColor: accent } },
      ...(option.toolbox?.feature?.dataView && {
        feature: {
          dataView: {
            backgroundColor: surface,
            textColor: text,
            textareaColor: token("bg"),
            textareaBorderColor: border,
            buttonColor: accent,
            buttonTextColor: token("on-accent"),
          },
        },
      }),
    },
    ...(option.legend && {
      legend: {
        textStyle: { color: text },
        inactiveColor: muted,
        pageTextStyle: { color: text },
        pageIconColor: accent,
        pageIconInactiveColor: muted,
      },
    }),
    ...(option.xAxis && { xAxis: axis, yAxis: axis }),
    dataZoom: (option.dataZoom || []).map(() => ({
      backgroundColor: token("bg"),
      borderColor: border,
      dataBackground: zoomBackground(muted),
      selectedDataBackground: zoomBackground(accent),
      fillerColor: echarts.color.modifyAlpha(accent, 0.15),
      handleStyle: { color: surface, borderColor: accent },
      moveHandleStyle: { color: muted },
      emphasis: {
        handleStyle: { borderColor: accent },
        moveHandleStyle: { color: accent },
      },
      textStyle: { color: text },
      brushStyle: { color: echarts.color.modifyAlpha(accent, 0.2) },
    })),
    series: option.series.map((series) => {
      let color = accent;
      if (series.id === "submissions") {
        color = ({ name }) => (name === "Fails" ? danger : accent);
      } else if (series.type === "pie") {
        // Keep category colours consistent across charts and legend filters.
        color = ({ name }) =>
          echarts.color.lerp(0.35, [colorHash(name), accent]);
      }
      return {
        itemStyle: { color },
        label: { color: text },
        ...(series.areaStyle && {
          areaStyle: { color: echarts.color.modifyAlpha(accent, 0.15) },
        }),
      };
    }),
  };
}

export function renderChart(target, option) {
  const chart = echarts.getInstanceByDom(target) || echarts.init(target);
  // Defer the draw until the colour merge below.
  chart.setOption(option, { lazyUpdate: true });

  // Replaying data or initial ranges would undo toolbox edits, zoom and filters.
  const paint = () => chart.setOption(chartColors(option));
  paint();
  observers.get(chart)?.disconnect();
  const observer = new MutationObserver(paint);
  observer.observe(document.documentElement, {
    attributes: true,
    attributeFilter: ["data-dee-theme", "data-dee-palette"],
  });
  observers.set(chart, observer);
  return chart;
}

export function disposeChart(target) {
  const chart = echarts.getInstanceByDom(target);
  observers.get(chart)?.disconnect();
  chart?.dispose();
}
