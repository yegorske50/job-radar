// Small control panel: shows what the collector is doing, and can stop a run.
// Runs are started from the Run button on the Job Radar page.
function refresh() {
  chrome.runtime.sendMessage({ cmd: "state" }, (r) => {
    document.getElementById("status").textContent =
      r ? (r.running ? "Running: " + r.status : "Idle. Press Run on the Job Radar page.") : "Not responding";
    document.getElementById("stop").disabled = !(r && r.running);
  });
}
document.getElementById("open").onclick = () => chrome.tabs.create({ url: "http://localhost:8000/" });
document.getElementById("stop").onclick = () => chrome.runtime.sendMessage({ cmd: "stop" }, refresh);
refresh();
setInterval(refresh, 1500);
