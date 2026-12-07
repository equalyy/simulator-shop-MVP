if (typeof Chart !== "undefined") {
  Chart.defaults.font.family = "Inter, Helvetica, Arial, sans-serif";
  Chart.defaults.color = "#52525b";
  const integers = new Intl.NumberFormat("ru-RU", { maximumFractionDigits: 0 });
  const rubles = new Intl.NumberFormat("ru-RU", { style: "currency", currency: "RUB" });

  function draw(name, series, currency = false) {
    const canvas = document.getElementById(name + "-chart");
    if (!canvas) return;
    const data = JSON.parse(document.getElementById(name + "-data").textContent);
    new Chart(canvas, {
      type: "bar",
      data: {
        labels: data.labels,
        datasets: series.map(([key, label, backgroundColor]) => ({
          label, backgroundColor,
          data: currency ? data[key].map(value => value / 100) : data[key],
          borderRadius: 5,
          maxBarThickness: 42,
        })),
      },
      options: {
        maintainAspectRatio: false,
        animation: matchMedia("(prefers-reduced-motion: reduce)").matches ? false : undefined,
        plugins: {
          legend: { align: "start", labels: { usePointStyle: true, padding: 14 } },
          tooltip: {
            callbacks: {
              label: item => item.dataset.label + " · " +
                (currency ? rubles.format(item.parsed.y) : integers.format(item.parsed.y) + " шт."),
            },
          },
        },
        scales: {
          x: { grid: { display: false } },
          y: {
            beginAtZero: true,
            border: { display: false },
            grid: { color: "#e4e4e7" },
            ticks: { precision: 0, callback: value => integers.format(value) },
          },
        },
      },
    });
  }

  draw("inventory", [["stock", "На складе", "#151d18"], ["demand", "Базовый спрос", "#9fd8b2"]]);
  draw("results", [["revenue", "Выручка", "#151d18"], ["profit", "Чистая прибыль", "#9fd8b2"]], true);
}
