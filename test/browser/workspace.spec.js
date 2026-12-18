import { test, expect } from "@playwright/test";
import { newProject, regularPins, FORMAT_VERSION } from "../../src/core.js";
import { readFile } from "node:fs/promises";

const store = "fantasyperf.project.v1";
const file = (project) => ({
  name: "board.json", mimeType: "application/json", buffer: Buffer.from(JSON.stringify(project)),
});

test("快捷键打开元件库直接搜索，取消不翻面，示例按需加载", async ({ page }) => {
  const requests = [];
  page.on("request", (request) => {
    if (request.url().includes("demo-project")) requests.push(request.url());
  });
  await page.goto("/");
  await page.locator('[data-view="back"]').click();
  await page.keyboard.press("c");
  const search = page.locator("#library-search");
  await expect(search).toBeFocused();
  await expect(search).toHaveValue("");
  await page.keyboard.type("555");
  await expect(page.locator("[data-library]")).toHaveCount(1);
  await page.locator(".modal-head [data-close]").click();
  await expect(page.locator('[data-view="back"]')).toHaveAttribute("aria-pressed", "true");
  expect(requests).toHaveLength(0);
  await page.locator('[data-action="demo"]').click();
  await page.locator("#create-project").click();
  await expect(page.locator("#summary")).toContainText("10 × 8");
  expect(requests).toHaveLength(1);
  await expect(page.locator(".reference-image")).toBeVisible();
  const zoom = async () => parseInt(await page.locator("#zoom-label").textContent(), 10);
  const withReference = await zoom();
  await page.locator(".reference-hide").click();
  await page.locator("#zoom-label").click();
  expect(await zoom()).toBeGreaterThan(withReference);
  await page.locator(".reference-restore").click();
  await page.locator("#zoom-label").click();
  expect(await zoom()).toBe(withReference);
});

test("连续调整行列时保留焦点，快捷键导出的项目包含保存元数据", async ({ page }) => {
  await page.goto("/");
  await page.locator("#cols").fill("17");
  await page.locator("#cols").press("Tab");
  await expect(page.locator("#rows")).toBeFocused();
  await page.locator("#rows").fill("9");
  await page.locator("#rows").press("Enter");
  await expect(page.locator("#board")).toBeFocused();
  await expect(page.locator(".board-size")).toContainText("40.64 × 20.32 mm");
  const pending = page.waitForEvent("download");
  await page.keyboard.press("Control+s");
  const data = JSON.parse(await readFile(await (await pending).path(), "utf8"));
  expect(data.board).toMatchObject({ cols: 17, rows: 9 });
  expect(data.version).toBe(FORMAT_VERSION);
  expect(Number.isFinite(Date.parse(data.meta.savedAt))).toBe(true);
});

test("鼠标窄窗编辑和撤销不受窗口宽度影响，强制预览始终只读", async ({ page }) => {
  await page.setViewportSize({ width: 768, height: 760 });
  await page.goto("/");
  await page.locator("#cols").fill("17");
  await page.locator("#cols").press("Enter");
  for (const width of [999, 680, 620, 390, 320, 1100]) {
    await page.setViewportSize({ width, height: 760 });
    await expect(page.locator("html")).toHaveAttribute("data-readonly", "false");
    await expect(page.locator("#board")).toBeInViewport();
    await expect(page.locator("#cols")).toHaveValue("17");
    expect(await page.evaluate(() => [".header", "footer", ".workspace"].every((selector) => {
      const element = document.querySelector(selector);
      return element.scrollWidth <= element.clientWidth;
    }))).toBe(true);
  }
  await page.locator('[data-action="undo"]').click();
  await expect(page.locator("#cols")).not.toHaveValue("17");
  await page.goto("/?view=1");
  await expect(page.locator("html")).toHaveAttribute("data-readonly", "true");
});

test("纯触摸大屏打开只读文件再接入鼠标，保留桌面原稿和历史边界", async ({ page }) => {
  const original = newProject(20, 15, "桌面原稿");
  await page.addInitScript(({ store, original }) => {
    localStorage.setItem(store, JSON.stringify(original));
    const media = window.matchMedia.bind(window);
    window.matchMedia = (query) => {
      if (!query.includes("pointer:")) return media(query);
      const device = new EventTarget();
      device.matches = query.includes("coarse");
      if (query.includes("fine")) window.attachMouse = () => {
        device.matches = true;
        device.dispatchEvent(new Event("change"));
      };
      return device;
    };
  }, { store, original });
  await page.goto("/");
  await page.locator("#file-input").setInputFiles(file(newProject(8, 8, "预览")));
  await expect(page.locator("#project-name")).toHaveValue("预览");
  await page.evaluate(() => window.attachMouse());
  await expect(page.locator("#project-name")).toHaveValue("桌面原稿");
  await expect(page.locator('[data-action="undo"]')).toBeDisabled();
  await expect(page.locator("#save-status")).toContainText("已自动保存");
  expect(await page.evaluate((key) => JSON.parse(localStorage.getItem(key)), store)).toEqual(original);
});

test("多选后从名称拖动整组，取消不会把预览写入自动存档", async ({ page }) => {
  const project = newProject(11, 9);
  project.objects = [3, 6].map((x) => ({
    id: "J" + x, type: "component", name: "J" + x, x, y: 4, rotation: 0,
    pins: regularPins("single", 1).map((p) => ({ ...p, label: "" })),
  }));
  await page.goto("/");
  await page.locator("#file-input").setInputFiles(file(project));
  await page.locator("#confirm-import").click();
  const box = await page.locator("#board").boundingBox();
  const center = box.x + box.width / 2, y = box.y + box.height / 2;
  const step = Math.min(28 * 3, (box.width - 100) / 12, (box.height - 160) / 10);
  await page.mouse.click(center - step * 2, y);
  await page.keyboard.down("Shift");
  await page.mouse.click(center + step, y);
  await page.keyboard.up("Shift");
  await expect(page.locator("#selection-hint")).toContainText("已选 2");
  const drag = async () => {
    await page.mouse.move(center - step * 2, y);
    await page.mouse.down();
    await page.mouse.move(center - step, y, { steps: 4 });
  };
  const positions = () => page.evaluate((key) =>
    JSON.parse(localStorage.getItem(key)).objects.map((o) => o.x), store);
  await drag();
  await page.evaluate(() => window.dispatchEvent(new Event("pagehide")));
  expect(await positions()).toEqual([3, 6]);
  await page.evaluate(() => window.dispatchEvent(new Event("blur")));
  await page.mouse.up();
  await drag();
  await page.mouse.up();
  await expect(page.locator("#save-status")).toContainText("已自动保存");
  expect(await positions()).toEqual([4, 7]);
  await page.keyboard.press("Control+z");
  await expect(page.locator("#save-status")).toContainText("已自动保存");
  expect(await positions()).toEqual([3, 6]);
});

test("分数缩放后两面孔阵对齐，跨线弧始终属于后绘制的跳线", async ({ page }) => {
  await page.goto("/");
  const result = await page.evaluate(async () => {
    const { drawScene, toScreen, viewsFor } = await import("/src/renderer.js");
    const { newProject } = await import("/src/core.js");
    const canvas = document.createElement("canvas"), ctx = canvas.getContext("2d");
    const project = newProject(19, 13);
    const state = { view: "split", camera: { zoom: 1.073, panX: 1.9, panY: -3.2 } };
    const size = { width: 1320, height: 600 };
    drawScene(canvas, project, state, size);
    const samples = viewsFor(size.width, size.height, "split").map((view) => {
      const { x, y } = toScreen({ x: 18, y: 12 }, project.board, view, state.camera);
      const red = (offset) => ctx.getImageData(Math.floor(x + offset), Math.floor(y), 1, 1).data[0];
      return red(0) - red(10);
    });
    project.objects = [
      { id: "1", type: "wire", name: "W1", color: "#111111", points: [{ x: 9, y: 1 }, { x: 9, y: 10 }] },
      { id: "2", type: "wire", name: "W2", color: "#ff0000", points: [{ x: 1, y: 3 }, { x: 14, y: 3 }] },
    ];
    const colors = [];
    const arc = ctx.arc.bind(ctx), stroke = ctx.stroke.bind(ctx);
    let bridge = false;
    ctx.arc = (...args) => { bridge = args[3] === Math.PI; arc(...args); };
    ctx.stroke = (...args) => {
      if (bridge) colors.push(ctx.strokeStyle);
      bridge = false;
      stroke(...args);
    };
    drawScene(canvas, project, state, size);
    project.objects.reverse();
    drawScene(canvas, project, state, size);
    return { samples, colors };
  });
  expect(result.samples.every((contrast) => contrast > 2)).toBe(true);
  expect(result.colors).toEqual(["#ff0000", "#111111"]);
});
