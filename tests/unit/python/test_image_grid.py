"""End-to-end headless GPU and interaction tests for Library.GUI ImageGrid, ImageTileCache, and ImageGallery."""

import os
import subprocess
from pathlib import Path

from src.runtime.link_plan.native_plan import NativePlanBuilder
from tests.unit.python.native_import_fixtures import REPO, apple_environment
from tests.unit.python.native_import_fixtures import native_compile as native_compile
from tests.unit.python.native_import_fixtures import native_project as native_project


def _run_btrc(native_project, native_compile, source_code: str) -> subprocess.CompletedProcess:
    source, _sdk, _triple = native_project
    root = source.parent.parent
    (root / "btrc.toml").write_text('manifest-version = 1\n[package]\nname = "imageGridE2E"\n')
    source.write_text(source_code)
    plan = root / "Probe.link.json"
    compiled = native_compile(source, plan_path=plan)
    if not compiled.successful:
        raise AssertionError(f"compile failed: {compiled.failure} {compiled.diagnostics}")
    generated = root / "Probe.c"
    generated.write_text(compiled.c_source)

    def runner(command, **kwargs):
        flags = ["-O2"] if Path(command[0]).name in {"clang", "clang++"} else []
        return subprocess.run([command[0], *flags, *command[1:]], env=apple_environment(), **kwargs)

    binary = root / "probe"
    NativePlanBuilder(runner=runner).build(
        plan_path=plan,
        generated_c=generated,
        output=binary,
        cc="/usr/bin/clang",
        cxx="/usr/bin/clang++",
    )
    return subprocess.run([str(binary)], capture_output=True, text=True, check=False, timeout=60)


def test_image_grid_dynamic_layouts_shapes_and_cache(native_project, native_compile):
    program = """import Library.UI.Native;
import Library.GPU.GPUDevice;
import Library.GPU.GPUTexture;
import Library.UI.Native.ImageGallery;
import Library.UI.Native.ImageGrid;
import Library.UI.Native.ImageTileCache;
import Library.UI.Native.MediaPagerInteraction;
import Library.UI.Native.ZoomGridInteraction;
import Library.Media.Image.Pixels;
import Library.System.FileSystem.IO;
import Library.Core.Math;
import Library.Testing;
import Library.Core.Collections.Vector;

class SyntheticSource implements IImageGridSource {
\tpublic int count;

\tpublic SyntheticSource(int count) { self.count = count; }

\tpublic int itemCount() { return self.count; }

\tpublic bool itemHasKnownAspectRatio(int index) { return false; }

\tpublic float itemAspectRatio(int index) {
\t\tif (index % 3 == 0) { return 0.6667f; }
\t\tif (index % 3 == 1) { return 1.5f; }
\t\treturn 1.3333f;
\t}

\tpublic bool itemDimmed(int index) { return false; }

\tpublic bool itemFlagged(int index) { return false; }

\tpublic Image decodeItem(int index, int maxEdge) {
\t\tImage img = Image(32, 32);
\t\tfor (int y = 0; y < 32; y++) {
\t\t\tfor (int x = 0; x < 32; x++) {
\t\t\t\timg.setPixel(x, y, RGBA(220, 60, 40, 255));
\t\t\t}
\t\t}
\t\treturn img;
\t}

\tpublic void onAspectRatioResolved(int index, float aspectRatio) {}
}

int main() {
\t/* Confirm ImageGridOptions defaults (Justified + Cover/CenterFill + Rect). */
\tImageGridOptions opts = ImageGridOptions();
\tExpect.isTrue(opts.layout == IMAGE_GRID_JUSTIFIED, "default layout is justified");
\tExpect.isTrue(opts.fit == IMAGE_FIT_COVER, "default fit is cover/center-fill");
\tExpect.isTrue(opts.shape == IMAGE_SHAPE_RECT, "default shape is rect");

\tSyntheticSource source = SyntheticSource(48);
\tVector<int> order = [];
\tfor (int i = 0; i < 48; i++) { order.push(i); }

\tGPUDevice device = GPUDevice.openHeadless();
\tImageMicroAtlas micro = ImageMicroAtlas(device, 64, 4096, 32);
\tImageThumbnailAtlas thumbs = ImageThumbnailAtlas(device, 1, 1024, 256);
\tImagePreviewCache previews = ImagePreviewCache(device, 4);
\tImageGrid? maybeGrid = ImageGrid.createForFormat(device, GPU_FORMAT_RGBA8_UNORM, 256);
\tif (maybeGrid == null) { throw "missing ImageGrid"; }
\tImageGrid grid = maybeGrid;
\tGPUTexture2D rt = GPUTexture2D.create(device, 1000, 640, GPU_FORMAT_RGBA8_UNORM, GPU_TEXTURE_USE_SAMPLED + GPU_TEXTURE_USE_RENDER_TARGET + GPU_TEXTURE_USE_COPY_SOURCE);

\t/* Seed item 0 (portrait 2:3): left half red, right half blue, full-cell packed. */
\tImage portrait = Image(40, 60);
\tfor (int y = 0; y < 60; y++) {
\t\tfor (int x = 0; x < 40; x++) {
\t\t\tportrait.setPixel(x, y, x < 20 ? RGBA(230, 30, 30, 255) : RGBA(30, 70, 235, 255));
\t\t}
\t}
\tImage solidGreen = Image(32, 32);
\tfor (int y = 0; y < 32; y++) {
\t\tfor (int x = 0; x < 32; x++) {
\t\t\tsolidGreen.setPixel(x, y, RGBA(30, 220, 50, 255));
\t\t}
\t}
\tmicro.uploadCell(0, portrait.scaled(32, 32));
\tfor (int i = 1; i < 48; i++) { micro.uploadCell(i, solidGreen); }

\t/* 1. Justified layout: constant outer border (gap) on left and right, shared row height. */
\tgrid.setLayout(IMAGE_GRID_JUSTIFIED);
\tgrid.setGap(8.0f);
\tgrid.setTargetTileSize(160.0f);
\tgrid.setCornerRadiusPx(5.0f);
\tint drawnJustified = grid.renderGridOffscreen(rt, source, order, micro, thumbs);
\tExpect.isTrue(drawnJustified > 8, "justified renders visible rows");
\tvar r0 = grid.lastVisibleRects.get(0);
\tfloat row0Right = 0.0f;
\tfor (int i = 0; i < grid.lastVisibleRects.length; i++) {
\t\tvar ri = grid.lastVisibleRects.get(i);
\t\tif (Math.fabs(ri.y - r0.y) < 1.0f) {
\t\t\tExpect.isTrue(Math.fabs(ri.height - r0.height) < 0.5f, "row items share height");
\t\t\trow0Right = ri.x + ri.width;
\t\t}
\t}
\tExpect.isTrue(Math.fabs(r0.x - 8.0f) < 0.5f, "justified left margin equals gap");
\tExpect.isTrue(Math.fabs(row0Right - 992.0f) < 1.0f, "justified right margin equals viewportW - gap");

\t/* 2. Dynamic runtime switch to Fixed Square (1:1) with CenterFill (Cover) vs Contain. */
\tgrid.setLayout(IMAGE_GRID_FIXED);
\tgrid.setFixedAspect(1.0f);
\tgrid.setFit(IMAGE_FIT_COVER);
\tgrid.setShape(IMAGE_SHAPE_RECT);
\tgrid.setCornerRadiusPx(0.0f);
\tint drawnSq = grid.renderGridOffscreen(rt, source, order, micro, thumbs);
\tExpect.isTrue(drawnSq > 8, "fixed square renders tiles");
\tvar sq0 = grid.lastVisibleRects.get(0);
\tExpect.isTrue(Math.fabs(sq0.width - sq0.height) < 1.5f, "fixed 1:1 produces square cells");
\tImage sqSnap = rt.readbackImage();
\t/* Portrait (0.667) inside square with COVER fills full width: left=red, right=blue. */
\tvar sqLeft = sqSnap.pixel((int)(sq0.x + sq0.width * 0.2f), (int)(sq0.y + sq0.height * 0.5f));
\tvar sqRight = sqSnap.pixel((int)(sq0.x + sq0.width * 0.8f), (int)(sq0.y + sq0.height * 0.5f));
\tExpect.isTrue(sqLeft.red > 180 && sqRight.blue > 180, "cover fills square width with photo pixels");

\t/* Switch to IMAGE_FIT_CONTAIN: portrait in square gets dark pillarbox bars on far left/right. */
\tgrid.setFit(IMAGE_FIT_CONTAIN);
\tgrid.renderGridOffscreen(rt, source, order, micro, thumbs);
\tImage containSnap = rt.readbackImage();
\tvar barPx = containSnap.pixel((int)(sq0.x + 3.0f), (int)(sq0.y + sq0.height * 0.5f));
\tExpect.isTrue(barPx.red < 60 && barPx.blue < 60, "contain renders pillarbox mat for portrait in square");

\t/* 3. Dynamic runtime switch to Fixed 4:3 rectangle + Circle shape (corners clip to background). */
\tgrid.setFixedAspect(4.0f / 3.0f);
\tgrid.setFit(IMAGE_FIT_COVER);
\tgrid.setShape(IMAGE_SHAPE_CIRCLE);
\tgrid.renderGridOffscreen(rt, source, order, micro, thumbs);
\tvar rect0 = grid.lastVisibleRects.get(0);
\tExpect.isTrue(Math.fabs((rect0.width / rect0.height) - (4.0f / 3.0f)) < 0.05f, "fixed 4:3 cell aspect");
\tImage circleSnap = rt.readbackImage();
\tvar cornerPx = circleSnap.pixel((int)(rect0.x + 2.0f), (int)(rect0.y + 2.0f));
\tExpect.isTrue(cornerPx.red < 40 && cornerPx.green < 40 && cornerPx.blue < 45, "circle shape clips tile corners to background");

\t/* 4. Dynamic runtime switch to Squircle, Capsule, and vertical column Masonry (constant outer border). */
\tgrid.setShape(IMAGE_SHAPE_SQUIRCLE);
\tgrid.renderGridOffscreen(rt, source, order, micro, thumbs);
\tgrid.setShape(IMAGE_SHAPE_CAPSULE);
\tgrid.renderGridOffscreen(rt, source, order, micro, thumbs);
\tgrid.setLayout(IMAGE_GRID_MASONRY);
\tgrid.setShape(IMAGE_SHAPE_RECT);
\tgrid.setCornerRadiusPx(5.0f);
\tint drawnMasonry = grid.renderGridOffscreen(rt, source, order, micro, thumbs);
\tExpect.isTrue(drawnMasonry > 8, "column masonry renders visible tiles");
\tvar m0 = grid.lastVisibleRects.get(0);
\tExpect.isTrue(m0.height > m0.width * 1.4f, "column masonry preserves portrait height");

\t/* 5. ImagePreviewCache active pinning & eviction + ImageTileStreamer cancellation. */
\tpreviews.setActiveItem(0);
\tpreviews.uploadImage(0, portrait);
\tfor (int k = 1; k <= 6; k++) { previews.uploadImage(k, solidGreen); }
\tExpect.isTrue(previews.has(0), "pinned active preview survives eviction");
\tImageTileTier tier = grid.renderPreviewOffscreen(rt, source, 0, micro, thumbs, previews);
\tExpect.isTrue(tier == IMAGE_TILE_PREVIEW, "resident preview renders directly from preview cache");

\tImageTileStreamer streamer = ImageTileStreamer(source, micro, thumbs, previews, 2, 8);
\tstreamer.beginViewportJump(10);
\tstreamer.requestThumbnail(10, true);
\tstreamer.pumpDispatch();
\tstreamer.drainUploads(2.0f, true);
\tExpect.intEq(streamer.totalCancelledGenerations, 1, "viewport jump cancels stale generation");
\tstreamer.close();

\t/* 6. MediaPagerInteraction + ZoomGridInteraction smoke check. */
\tMediaPagerInteraction pager = MediaPagerInteraction();
\tpager.open(1, 10, 1.5);
\tExpect.intEq(pager.stepImmediate(1), 2, "pager step advances");
\tZoomGridInteraction zg = ZoomGridInteraction(180.0, 56.0, 0.56, 1.18);
\tvar z = zg.magnify(AppMagnifyEvent(0.2, 400.0, 300.0, APP_GESTURE_BEGAN), 800.0, 3);
\tbool zoomUpdated = false;
\tswitch (z.tag) {
\t\tcase ZoomGridAction.Updated: {
\t\t\tzoomUpdated = z.data.Updated.cellWidth > 200.0;
\t\t\tbreak;
\t\t}
\t\tdefault: { break; }
\t}
\tExpect.isTrue(zoomUpdated, "zoom grid magnify returns Updated with scaled width");
\tExpect.isTrue(zg.cellWidth > 200.0, "zoom grid scales continuously");

\trt.close();
\tgrid.close();
\tpreviews.close();
\tthumbs.close();
\tmicro.close();
\tdevice.close();
\tprint("PASS_IMAGE_GRID_STDLIB\\n");
\treturn 0;
}
"""
    res = _run_btrc(native_project, native_compile, program)
    assert res.returncode == 0, (res.stdout, res.stderr)
    assert "PASS_IMAGE_GRID_STDLIB" in res.stdout


def test_pager_settle_animation_and_dock_scrubber(native_project, native_compile):
    program = """import Library.UI.Native;
import Library.UI.Native.FilmstripScrubber;
import Library.UI.Native.MediaPagerInteraction;
import Library.System.FileSystem.IO;
import Library.Core.Math;
import Library.Testing;

int main() {
\t/* 1. Regression oracle for drag-to-next-photo settle animation bug:
\t * Calling setAspectRatio() and onResize() every frame during settle MUST NOT reset page to 0. */
\tMediaPagerInteraction pager = MediaPagerInteraction();
\tpager.open(2, 20, 1.5);
\tdouble stageW = 1200.0;
\tdouble stageH = 800.0;
\tpager.pointerDown(800.0, 400.0, stageW, stageH, 0.0);
\tpager.pointerMove(600.0, 400.0, stageW, stageH, 20.0);
\tpager.pointerMove(300.0, 400.0, stageW, stageH, 40.0);
\tExpect.isTrue(pager.page < -400.0, "drag left moves page negative");
\tbool wasTap = pager.pointerUp(stageW, stageH, 45.0, false);
\tExpect.isTrue(!wasTap, "drag release is not a tap");
\tExpect.isTrue(pager.animating, "release starts settle animation to next photo");
\tExpect.intEq(pager.index, 3, "release commits to next photo immediately for back-to-back swipes");
\tExpect.isTrue(pager.page > 400.0, "new photo starts beside center where it was on screen");

\t/* Simulate 120fps render loop calling setAspectRatio every frame (even with refined ratio). */
\tdouble prevPage = pager.page;
\tint animatedFrames = 0;
\tbool committed = false;
\tfor (int step = 1; step <= 40; step++) {
\t\tdouble tMs = 45.0 + (double)step * 8.0;
\t\t/* Even if preview finishes decoding mid-animation with slightly different ratio: */
\t\tpager.setAspectRatio(1.501, stageW, stageH);
\t\tpager.onResize(stageW, stageH);
\t\tvar out = pager.tick(tMs, stageW, stageH);
\t\tswitch (out.tag) {
\t\t\tcase PagerEvent.IndexChanged: {
\t\t\t\tint idx = out.data.IndexChanged.index;
\t\t\t\tExpect.intEq(idx, 3, "tick reports the committed next photo index once");
\t\t\t\tcommitted = true;
\t\t\t\tbreak;
\t\t\t}
\t\t\tdefault: { break; }
\t\t}
\t\tExpect.isTrue(pager.page <= prevPage + 0.01, "page slides monotonically toward 0");
\t\tif (!pager.animating) {
\t\t\tExpect.isTrue(Math.fabs(pager.page) < 0.01, "settles cleanly at page 0");
\t\t\tbreak;
\t\t}
\t\tExpect.isTrue(pager.page > 0.0, "page must never snap to 0 early during settle animation");
\t\tprevPage = pager.page;
\t\tanimatedFrames++;
\t}
\tExpect.isTrue(committed, "settle animation reported committed index change");
\tExpect.isTrue(!pager.animating && Math.fabs(pager.page) < 0.01, "settle animation landed at page 0");
\tExpect.isTrue(animatedFrames >= 15, "smooth multi-frame slide animation before landing");

\t/* 1b. Cursor-anchored interactive swipe-down shrink + release-to-grid-tile animation oracle:
\t * Pulling down shrinks pinned to the mouse cursor (bottom-right), then release flies smoothly into the top-left grid tile. */
\tpager.open(4, 20, 1.5);
\tpager.setDismissTargetRect(80.0, 60.0, 200.0, 133.0);
\tAppKeyModifiers noModPull = AppKeyModifiers(false, false, false, false);
\tpager.scroll(AppScrollEvent(0.0, 40.0, 960.0, 640.0, true, APP_SCROLL_BEGAN, APP_SCROLL_NONE, noModPull), 1.0, stageW, stageH, 100.0);
\tpager.scroll(AppScrollEvent(0.0, 140.0, 960.0, 640.0, true, APP_SCROLL_CHANGED, APP_SCROLL_NONE, noModPull), 1.0, stageW, stageH, 120.0);
\tExpect.isTrue(pager.zoom < 0.85, "pulling down shrinks photo");
\tExpect.isTrue(pager.x > 50.0 && pager.y > 30.0, "pulling down shrinks toward bottom-right mouse cursor");
\tExpect.isTrue(Math.fabs((pager.x + 360.0 * pager.zoom) - 360.0) < 0.05 && Math.fabs((pager.y + 240.0 * pager.zoom) - 240.0) < 0.05, "pixel under cursor stays pinned during interactive shrink");
\tExpect.isTrue(Math.fabs(pager.pull) < 0.01, "interactive pull drives transform directly without bottom-drop offset");
\tExpect.isTrue(pager.shade < 0.75, "backdrop fades smoothly to reveal grid while pulling");
\tpager.scroll(AppScrollEvent(0.0, 0.0, 960.0, 640.0, true, APP_SCROLL_ENDED, APP_SCROLL_NONE, noModPull), 1.0, stageW, stageH, 130.0);
\tExpect.isTrue(pager.isDismissPending(), "release past threshold requests dismiss");
\tpager.beginDismiss(stageW, stageH, 130.0);
\tdouble prevXD = pager.x;
\tdouble prevYD = pager.y;
\tbool dismissed = false;
\tfor (int ds = 1; ds <= 50; ds++) {
\t\tvar dout = pager.tick(130.0 + (double)ds * 8.0, stageW, stageH);
\t\tExpect.isTrue(pager.x <= prevXD + 0.01 && pager.y <= prevYD + 0.01, "on release, photo animates monotonically from cursor toward top-left grid tile");
\t\tprevXD = pager.x;
\t\tprevYD = pager.y;
\t\tswitch (dout.tag) {
\t\t\tcase PagerEvent.Dismissed: { dismissed = true; break; }
\t\t\tdefault: { break; }
\t\t}
\t\tif (dismissed) { break; }
\t}
\tExpect.isTrue(dismissed, "cursor-to-tile dismiss completes cleanly");
\tExpect.isTrue(Math.fabs(pager.x - (-420.0)) < 1.0 && Math.fabs(pager.y - (-273.5)) < 1.0, "dismiss lands on exact grid tile center");

\t/* 1c. Click-and-drag down from the top half keeps the grabbed pixel glued to the cursor (never wobbles upward),
\t * then flies cleanly into the target grid tile on release. */
\tpager.open(5, 20, 1.5);
\tpager.setDismissTargetRect(920.0, 560.0, 200.0, 133.0);
\tpager.pointerDown(600.0, 160.0, stageW, stageH, 400.0);
\tdouble prevDragY = pager.y;
\tfor (int step = 1; step <= 3; step++) {
\t\tdouble curY = 160.0 + (double)step * 100.0;
\t\tpager.pointerMove(600.0, curY, stageW, stageH, 400.0 + (double)step * 20.0);
\t\tExpect.isTrue(pager.y > prevDragY, "click-drag down from top half moves monotonically downward");
\t\tExpect.isTrue(Math.fabs((pager.y + (-240.0) * pager.zoom) - (curY - 400.0)) < 0.05, "grabbed pixel stays glued to live mouse cursor while shrinking");
\t\tprevDragY = pager.y;
\t}
\tpager.pointerUp(stageW, stageH, 470.0, false);
\tExpect.isTrue(pager.isDismissPending(), "click-drag down past threshold requests dismiss");
\tpager.beginDismiss(stageW, stageH, 470.0);
\tvar dragDismissEnd = pager.tick(800.0, stageW, stageH);
\tbool dragDismissed = false;
\tswitch (dragDismissEnd.tag) {
\t\tcase PagerEvent.Dismissed: { dragDismissed = true; break; }
\t\tdefault: { break; }
\t}
\tExpect.isTrue(dragDismissed, "click-drag dismiss completes");
\tExpect.isTrue(Math.fabs(pager.x - 420.0) < 1.0 && Math.fabs(pager.y - 226.5) < 1.0, "click-drag dismiss lands on exact bottom-right grid tile center");

\t/* 2. Dock-style FilmstripScrubber interaction oracle:
\t * Auto-hidden pill -> tap expands & pins -> two-finger scroll -> click-drag scrub -> tap selects -> tap outside collapses. */
\tFilmstripScrubber scrubber = FilmstripScrubber();
\tscrubber.reset(50, 0);
\tExpect.isTrue(!scrubber.isExpanded(), "starts auto-hidden as tiny pill");
\tvar pill = scrubber.collapsedPillRect(stageW, stageH, 1.0);
\tExpect.isTrue(pill.height <= 10.0f && pill.width <= 120.0f, "collapsed pill is compact");

\t/* Tap on collapsed pill expands and pins open. */
\tAppKeyModifiers noMod = AppKeyModifiers(false, false, false, false);
\tAppPointerEvent tapDown = AppPointerEvent(APP_POINTER_PRESSED, APP_POINTER_BUTTON_PRIMARY, stageW * 0.5, stageH - 12.0, noMod, 1);
\tvar o1 = scrubber.onPointer(tapDown, stageW * 0.5, stageH - 12.0, stageW, stageH, 1.0, 100.0);
\tbool o1Consumed = false;
\tswitch (o1.tag) {
\t\tcase ScrubberEvent.Consumed: { o1Consumed = true; break; }
\t\tdefault: { break; }
\t}
\tExpect.isTrue(o1Consumed, "tapping collapsed pill consumes press");
\tExpect.isTrue(scrubber.isPinnedOpen(), "tapping collapsed pill pins Dock open");
\tfor (int f = 1; f <= 30; f++) {
\t\tscrubber.tick(100.0 + (double)f * 10.0, stageW, stageH, 1.0);
\t}
\tExpect.isTrue(scrubber.openProgress > 0.95, "Dock smoothly animates to expanded");
\tvar tiles = scrubber.layoutVisibleTiles(stageW, stageH, 1.0);
\tExpect.isTrue(tiles.length > 5, "expanded Dock lays out visible thumbnails");

\t/* Two-finger horizontal scroll over expanded Dock scrolls scrubber and consumes event. */
\tdouble scrollBefore = scrubber.scrollX;
\tAppScrollEvent hScroll = AppScrollEvent(-120.0, 0.0, stageW * 0.5, stageH - 40.0, true, APP_SCROLL_CHANGED, APP_SCROLL_NONE, noMod);
\tbool scrollHandled = scrubber.onScroll(hScroll, 1.0, stageW, stageH, 450.0);
\tExpect.isTrue(scrollHandled, "two-finger scroll over expanded Dock is consumed");
\tExpect.isTrue(scrubber.scrollX > scrollBefore + 50.0, "two-finger horizontal scroll advances filmstrip");

\t/* Click-and-drag scrubbing inside expanded Dock moves scrollX with momentum. */
\tdouble beforeDrag = scrubber.scrollX;
\tAppPointerEvent dDown = AppPointerEvent(APP_POINTER_PRESSED, APP_POINTER_BUTTON_PRIMARY, 700.0, stageH - 40.0, noMod, 1);
\tAppPointerEvent dMove = AppPointerEvent(APP_POINTER_DRAGGED, APP_POINTER_BUTTON_PRIMARY, 520.0, stageH - 40.0, noMod, 1);
\tAppPointerEvent dUp = AppPointerEvent(APP_POINTER_RELEASED, APP_POINTER_BUTTON_PRIMARY, 520.0, stageH - 40.0, noMod, 1);
\tscrubber.onPointer(dDown, 700.0, stageH - 40.0, stageW, stageH, 1.0, 500.0);
\tscrubber.onPointer(dMove, 520.0, stageH - 40.0, stageW, stageH, 1.0, 520.0);
\tvar dragOut = scrubber.onPointer(dUp, 520.0, stageH - 40.0, stageW, stageH, 1.0, 530.0);
\tbool dragConsumed = false;
\tswitch (dragOut.tag) {
\t\tcase ScrubberEvent.Consumed: { dragConsumed = true; break; }
\t\tdefault: { break; }
\t}
\tExpect.isTrue(dragConsumed, "drag scrub does not accidentally fire tap select");
\tExpect.isTrue(scrubber.scrollX > beforeDrag + 150.0, "drag scrub translates filmstrip");

\t/* Tap on a visible thumbnail jumps directly to that photo. */
\tvar afterTiles = scrubber.layoutVisibleTiles(stageW, stageH, 1.0);
\tvar targetSlot = afterTiles.get(afterTiles.length / 2);
\tdouble tapX = (double)(targetSlot.x + targetSlot.width * 0.5f);
\tdouble tapY = (double)(targetSlot.y + targetSlot.height * 0.5f);
\tscrubber.onPointer(AppPointerEvent(APP_POINTER_PRESSED, APP_POINTER_BUTTON_PRIMARY, tapX, tapY, noMod, 1), tapX, tapY, stageW, stageH, 1.0, 600.0);
\tvar selOut = scrubber.onPointer(AppPointerEvent(APP_POINTER_RELEASED, APP_POINTER_BUTTON_PRIMARY, tapX, tapY, noMod, 1), tapX, tapY, stageW, stageH, 1.0, 615.0);
\tint selPos = -1;
\tswitch (selOut.tag) {
\t\tcase ScrubberEvent.SelectedPosition: { selPos = selOut.data.SelectedPosition.position; break; }
\t\tdefault: { break; }
\t}
\tExpect.isTrue(selPos >= 0, "tapping scrubber thumbnail selects photo");
\tExpect.intEq(selPos, targetSlot.visiblePos, "selected position matches tapped thumbnail");

\t/* Tapping outside expanded Dock collapses it back to tiny pill. */
\tvar outTap = scrubber.onPointer(AppPointerEvent(APP_POINTER_PRESSED, APP_POINTER_BUTTON_PRIMARY, 600.0, 200.0, noMod, 1), 600.0, 200.0, stageW, stageH, 1.0, 700.0);
\tbool outIgnored = false;
\tswitch (outTap.tag) {
\t\tcase ScrubberEvent.Ignored: { outIgnored = true; break; }
\t\tdefault: { break; }
\t}
\tExpect.isTrue(outIgnored, "tap outside Dock passes through to viewer");
\tfor (int f = 1; f <= 40; f++) {
\t\tscrubber.tick(700.0 + (double)f * 12.0, stageW, stageH, 1.0);
\t}
\tExpect.isTrue(scrubber.openProgress < 0.05, "Dock smoothly auto-hides back to collapsed pill");

\tprint("PASS_PAGER_AND_SCRUBBER\\n");
\treturn 0;
}
"""
    res = _run_btrc(native_project, native_compile, program)
    assert res.returncode == 0, (res.stdout, res.stderr)
    assert "PASS_PAGER_AND_SCRUBBER" in res.stdout


# The scenes of the committed references in tests/fixtures/gpu/image_grid. They
# were captured from the WGSL ImageGrid on wgpu-native over Metal (07e5f46c1,
# before the port to @gpu shaders) with this program, its target created by
# GPUTexture.create2D and each frame written with PNG.encode.
REFERENCE_SCENES = """import Library.UI.Native;
import Library.GPU.GPUDevice;
import Library.GPU.GPUTexture;
import Library.UI.Native.ImageGrid;
import Library.UI.Native.ImageTileCache;
import Library.Media.Image;
import Library.Media.Image.PNG;
import Library.System.FileSystem.IO;
import Library.Core.Collections.Vector;

/* Twenty-four items of four shapes, each photo split into two colours so the
 * cover and contain crops show; some dimmed, some flagged. */
class ReferenceSource implements IImageGridSource {
\tpublic int itemCount() { return 24; }

\tpublic bool itemHasKnownAspectRatio(int index) { return true; }

\tpublic float itemAspectRatio(int index) {
\t\tif (index % 4 == 0) { return 0.6667f; }
\t\tif (index % 4 == 1) { return 1.5f; }
\t\tif (index % 4 == 2) { return 1.0f; }
\t\treturn 1.7778f;
\t}

\tpublic bool itemDimmed(int index) { return index % 7 == 3; }

\tpublic bool itemFlagged(int index) { return index % 5 == 1; }

\tpublic Image decodeItem(int index, int maxEdge) { return ReferenceSource.photo(index, 32, 32); }

\tpublic void onAspectRatioResolved(int index, float aspectRatio) {}

\tclass Image photo(int index, int width, int height) {
\t\tvar image = Image(width, height);
\t\tint red = (index * 37) % 180 + 50;
\t\tint green = (index * 71) % 180 + 50;
\t\tint blue = (index * 113) % 180 + 50;
\t\tfor (int y = 0; y < height; y++) {
\t\t\tfor (int x = 0; x < width; x++) {
\t\t\t\timage.setPixel(x, y, x < width / 2 ? RGBA(red, green, 40, 255) : RGBA(40, green, blue, 255));
\t\t\t}
\t\t}
\t\treturn image;
\t}
}

class ReferenceScenes {
\t/* Renders scene `index` (0 to 6) into `target`. */
\tclass void render(int index, ImageGrid grid, ReferenceSource source, Vector<int> order, ImageMicroAtlas micro, ImageThumbnailAtlas thumbs, ImagePreviewCache previews, @TEXTURE@ target) {
\t\tgrid.selectedItemIndex = -1;
\t\tgrid.hoveredItemIndex = -1;
\t\tgrid.scrollY = 0.0f;
\t\tgrid.setGap(8.0f);
\t\tgrid.setTargetTileSize(96.0f);
\t\tgrid.setFit(IMAGE_FIT_COVER);
\t\tif (index == 0) {
\t\t\tgrid.setLayout(IMAGE_GRID_JUSTIFIED); grid.setShape(IMAGE_SHAPE_RECT); grid.setCornerRadiusPx(6.0f);
\t\t} else if (index == 1) {
\t\t\tgrid.setLayout(IMAGE_GRID_FIXED); grid.setFixedAspect(1.0f); grid.setFit(IMAGE_FIT_CONTAIN); grid.setShape(IMAGE_SHAPE_RECT); grid.setCornerRadiusPx(0.0f);
\t\t} else if (index == 2) {
\t\t\tgrid.setLayout(IMAGE_GRID_FIXED); grid.setFixedAspect(4.0f / 3.0f); grid.setShape(IMAGE_SHAPE_CIRCLE);
\t\t} else if (index == 3) {
\t\t\tgrid.setLayout(IMAGE_GRID_FIXED); grid.setFixedAspect(1.0f); grid.setShape(IMAGE_SHAPE_SQUIRCLE);
\t\t\tgrid.selectedItemIndex = 2; grid.hoveredItemIndex = 3;
\t\t} else if (index == 4) {
\t\t\tgrid.setLayout(IMAGE_GRID_MASONRY); grid.setShape(IMAGE_SHAPE_CAPSULE); grid.scrollY = 40.0f;
\t\t}
\t\tif (index <= 4) { grid.renderGridOffscreen(target, source, order, micro, thumbs); return; }
\t\tgrid.renderPreviewOffscreen(target, source, index == 5 ? 0 : 5, micro, thumbs, previews);
\t}
}

int main() {
\tvar source = ReferenceSource();
\tVector<int> order = [];
\tfor (int i = 0; i < 24; i++) { order.push(i); }
\tGPUDevice device = GPUDevice.openHeadless();
\tvar micro = ImageMicroAtlas(device, 64, 1024, 32);
\tvar thumbs = ImageThumbnailAtlas(device, 1, 1024, 256);
\tvar previews = ImagePreviewCache(device, 4);
\tfor (int i = 0; i < 24; i++) { micro.uploadCell(i, ReferenceSource.photo(i, 32, 32)); }
\t/* Item 1 also has a thumbnail, which a tile prefers to its micro cell. */
\tthumbs.uploadTile(1, ReferenceSource.photo(9, 256, 256), 0);
\tpreviews.setActiveItem(0);
\tpreviews.uploadImage(0, ReferenceSource.photo(11, 60, 90));
\tImageGrid? created = ImageGrid.createForFormat(device, GPU_FORMAT_RGBA8_UNORM, 256);
\tif (created == null) { throw "missing ImageGrid"; }
\tImageGrid grid = created;
\tvar target = @CREATE@;
\t@BODY@
\ttarget.close();
\tgrid.close();
\tpreviews.close();
\tthumbs.close();
\tmicro.close();
\tdevice.close();
\treturn 0;
}
"""

REFERENCE_COMPARE = """int failures = 0;
\tfor (int scene = 0; scene < 7; scene++) {
\t\tReferenceScenes.render(scene, grid, source, order, micro, thumbs, previews, target);
\t\tvar drawn = target.readbackImage();
\t\tvar file = File(f"@REFERENCE@/Scene{scene}.png", "rb");
\t\tif (!file.ok()) { throw "missing ImageGrid reference"; }
\t\tvar expected = PNG.decode(file.readBytes());
\t\tfile.close();
\t\tif (drawn.width != expected.width || drawn.height != expected.height) { throw "ImageGrid reference has another size"; }
\t\tint differing = 0;
\t\tfor (int y = 0; y < drawn.height; y++) {
\t\t\tfor (int x = 0; x < drawn.width; x++) {
\t\t\t\tvar a = drawn.pixel(x, y);
\t\t\t\tvar b = expected.pixel(x, y);
\t\t\t\tif (Math.abs(a.red - b.red) > 1 || Math.abs(a.green - b.green) > 1 || Math.abs(a.blue - b.blue) > 1 || Math.abs(a.alpha - b.alpha) > 1) { differing++; }
\t\t\t}
\t\t}
\t\tprint(f"scene {scene}: {differing} pixels differ by more than 1/255\\n");
\t\tfailures += differing;
\t}
\tif (failures == 0) { print("PASS_IMAGE_GRID_REFERENCE\\n"); }"""


def test_image_grid_matches_committed_reference(native_project, native_compile):
    """Every grid shape, fit and layout and both preview paths match the WGSL renderer within 1/255."""
    references = REPO / "tests/fixtures/gpu/image_grid"
    program = (
        REFERENCE_SCENES.replace("@TEXTURE@", "GPUTexture2D")
        .replace(
            "@CREATE@",
            "GPUTexture2D.create(device, 480, 300, GPU_FORMAT_RGBA8_UNORM, "
            "GPU_TEXTURE_USE_SAMPLED + GPU_TEXTURE_USE_RENDER_TARGET + GPU_TEXTURE_USE_COPY_SOURCE)",
        )
        .replace("@BODY@", REFERENCE_COMPARE.replace("@REFERENCE@", str(references)))
        .replace(
            "import Library.Core.Collections.Vector;",
            "import Library.Core.Collections.Vector;\nimport Library.Core.Math;",
        )
    )
    res = _run_btrc(native_project, native_compile, program)
    assert res.returncode == 0, (res.stdout, res.stderr)
    assert "PASS_IMAGE_GRID_REFERENCE" in res.stdout, res.stdout


def test_image_gallery_preserves_window_handlers_and_reentrant_close(native_project, native_compile):
    """ImageGallery leaves window state/screen slots free for hosts and retires its scope on re-entrant close."""
    source, _sdk, _triple = native_project
    root = source.parent.parent
    (root / "btrc.toml").write_text('manifest-version = 1\n[package]\nname = "imageGalleryLifecycleE2E"\n')
    program = """import Library.Core.Collections.Vector;
import Library.GPU.GPUPresentation;
import Library.Interop.Callback;
import Library.Media.Image.Pixels;
import Library.Testing;
import Library.UI.Native;
import Library.UI.Native.App;
import Library.UI.Native.IGPUView;
import Library.UI.Native.IView;
import Library.UI.Native.IWindow;
import Library.UI.Native.ImageGallery;
import Library.UI.Native.ImageGrid;
import Library.UI.Native.ImageTileCache;

class LifecycleSource implements IImageGridSource {
	public int itemCount() { return 1; }
	public bool itemHasKnownAspectRatio(int index) { return true; }
	public float itemAspectRatio(int index) { return 1.0f; }
	public bool itemDimmed(int index) { return false; }
	public bool itemFlagged(int index) { return false; }
	public Image decodeItem(int index, int maxEdge) { return Image(8, 8); }
	public void onAspectRatioResolved(int index, float aspectRatio) {}
}

class HostStateObserver implements IWindowStateHandler {
	public int calls = 0;
	public @ui void stateChanged(WindowState state) { self.calls++; }
}

class HostScreenObserver implements IWindowScreenHandler {
	public int calls = 0;
	public @ui void screenChanged(WindowState state) { self.calls++; }
}

class ActiveDisplayFrameReg implements ICallbackRegistration {
	private IWindowDisplayFrameHandler? _handler;
	private bool _open = true;
	private int _active = 0;

	public ActiveDisplayFrameReg(IWindowDisplayFrameHandler handler) {
		self._handler = handler;
	}

	public bool isOpen() { return self._open; }

	public void invoke(DisplayFrameEvent event) {
		if (!self._open) { return; }
		var handler = self._handler;
		if (handler == null) { return; }
		self._active++;
		try { handler.displayFrame(event); }
		finally {
			self._active--;
			if (!self._open && self._active == 0) { self._handler = null; }
		}
	}

	public CallbackCancellation cancel() {
		self._open = false;
		if (self._active > 0) { return CALLBACK_CANCELLATION_PENDING; }
		self._handler = null;
		return CALLBACK_CANCELLATION_COMPLETE;
	}

	public CallbackCancellation pollCompletion() {
		if (self._open) { return CALLBACK_CANCELLATION_NOT_REQUESTED; }
		if (self._active > 0) { return CALLBACK_CANCELLATION_PENDING; }
		self._handler = null;
		return CALLBACK_CANCELLATION_COMPLETE;
	}
}

class ReentrantCloseWindow implements IWindow {
	private IWindow _inner;
	public bool simulatedOpen = true;
	public Vector<ActiveDisplayFrameReg> frameRegs = [];

	public ReentrantCloseWindow(IWindow inner) { self._inner = inner; }

	public IWindowCloseTransaction? requestClose(WindowCloseReason reason) { return self._inner.requestClose(reason); }
	public ICallbackRegistration onCloseRequested(IWindowCloseRequestHandler handler, CallbackScope owner) { return self._inner.onCloseRequested(handler, owner); }
	public WindowState state() { return self._inner.state(); }
	public ICallbackRegistration onStateChanged(IWindowStateHandler handler, CallbackScope owner) { return self._inner.onStateChanged(handler, owner); }
	public ICallbackRegistration onScreenChanged(IWindowScreenHandler handler, CallbackScope owner) { return self._inner.onScreenChanged(handler, owner); }
	public bool supportsMode(WindowMode mode) { return self._inner.supportsMode(mode); }
	public void setFullScreen(bool fullScreen) { self._inner.setFullScreen(fullScreen); }
	public bool isFullScreen() { return self._inner.isFullScreen(); }
	public void setPointerLock(bool locked) { self._inner.setPointerLock(locked); }
	public bool isPointerLocked() { return self._inner.isPointerLocked(); }
	public void setKeyboardGrab(bool grabbed) { self._inner.setKeyboardGrab(grabbed); }
	public bool isKeyboardGrabbed() { return self._inner.isKeyboardGrabbed(); }
	public ICallbackRegistration onModeChanged(IWindowModeHandler handler, CallbackScope owner) { return self._inner.onModeChanged(handler, owner); }
	public ICallbackRegistration onPointerMotion(IWindowPointerMotionHandler handler, CallbackScope owner) { return self._inner.onPointerMotion(handler, owner); }
	public bool isOpen() { return self.simulatedOpen && self._inner.isOpen(); }
	public string title() { return self._inner.title(); }
	public void setTitle(string title) { self._inner.setTitle(title); }
	public double contentWidth() { return self._inner.contentWidth(); }
	public double contentHeight() { return self._inner.contentHeight(); }
	public void setContentSize(double width, double height) { self._inner.setContentSize(width, height); }
	public void setMinimumContentSize(double width, double height) { self._inner.setMinimumContentSize(width, height); }
	public void setDarkAppearance(bool dark) { self._inner.setDarkAppearance(dark); }
	public void inheritAppearance() { self._inner.inheritAppearance(); }
	public bool setBackdrop(WindowBackdrop kind) { return self._inner.setBackdrop(kind); }
	public string backdropLimitation() { return self._inner.backdropLimitation(); }
	public IView? root() { return self._inner.root(); }
	public void attachRoot(IView view) { self._inner.attachRoot(view); }
	public IView? detachRoot() { return self._inner.detachRoot(); }
	public void show() { self._inner.show(); }
	public void presentSheet(IWindow parent) { self._inner.presentSheet(parent); }
	public void hide() { self._inner.hide(); }
	public bool isVisible() { return self._inner.isVisible(); }
	public bool isFocused() { return self._inner.isFocused(); }
	public void showAlert(string title, string message) { self._inner.showAlert(title, message); }
	public int confirm(string title, string message, Vector<string> buttons) { return self._inner.confirm(title, message, buttons); }
	public string? prompt(string title, string message, string defaultValue = "", string placeholder = "", string confirmLabel = "OK", string cancelLabel = "Cancel") { return self._inner.prompt(title, message, defaultValue, placeholder, confirmLabel, cancelLabel); }
	public void beginBatchUpdates() { self._inner.beginBatchUpdates(); }
	public void endBatchUpdates() { self._inner.endBatchUpdates(); }
	public void batchUpdates(IWindowBatchWork work) { self._inner.batchUpdates(work); }
	public ICallbackRegistration onKey(IWindowKeyHandler handler, CallbackScope owner) { return self._inner.onKey(handler, owner); }
	public CallbackScope scope() { return self._inner.scope(); }
	public ICallbackRegistration onDisplayFrame(IWindowDisplayFrameHandler handler, CallbackScope owner) {
		var reg = ActiveDisplayFrameReg(handler);
		owner.track(reg);
		self.frameRegs.push(reg);
		return reg;
	}
	public void setDisplayFrameActive(bool active) {}
	public bool isDisplayFrameActive() { return false; }
	public void setDisplayFramePacing(DisplayFramePacing pacing) {}
	public DisplayFramePacing displayFramePacing() { return DISPLAY_FRAME_PACING_DISPLAY; }
	public void requestPresentation(unsigned long long sequence) { self._inner.requestPresentation(sequence); }
	public GPUPresentation presentation(unsigned long long sequence) { return self._inner.presentation(sequence); }
	public CallbackCancellation close() { return self._inner.close(); }
	public CallbackCancellation pollClose() { return self._inner.pollClose(); }

	public void fireClosedDisplayFrame() {
		self.simulatedOpen = false;
		var ev = DisplayFrameEvent(1000000000ULL, 1016666667ULL, 60000, 2.0, 1ULL);
		for reg in self.frameRegs {
			if (reg.isOpen()) { reg.invoke(ev); }
		}
	}
}

int main() {
	GUI.initialize(32);
	var realWindow = GUI.createWindow("GalleryLifecycle", 320.0, 240.0);
	var view = GUI.createGPUView(false);
	realWindow.attachRoot(view);

	// 1. Host app must be able to register onStateChanged and onScreenChanged AFTER constructing ImageGallery.
	var gallery = ImageGallery(realWindow, view, LifecycleSource(), null, false, false);
	var hostScope = CallbackScope();
	var stateObs = HostStateObserver();
	var screenObs = HostScreenObserver();
	realWindow.onStateChanged(stateObs, hostScope);
	realWindow.onScreenChanged(screenObs, hostScope);
	gallery.close();
	hostScope.cancel();

	// 2. Re-entrant ImageGallery.close() from inside displayFrame() must retire its pending scope without SIGABRT.
	var reentrantWindow = ReentrantCloseWindow(realWindow);
	var gallery2 = ImageGallery(reentrantWindow, view, LifecycleSource(), null, false, false);
	Expect.isTrue(reentrantWindow.frameRegs.length == 1, "gallery registered display-frame handler");
	reentrantWindow.fireClosedDisplayFrame();
	Expect.isTrue(!reentrantWindow.frameRegs.get(0).isOpen(), "re-entrant close cancelled display-frame registration");

	realWindow.close();
	GUI.close();
	print("PASS_IMAGE_GALLERY_LIFECYCLE\\n");
	return 0;
}
"""
    source.write_text(program, encoding="utf-8")
    plan = root / "Probe.link.json"
    compiled = native_compile(source, plan_path=plan)
    if not compiled.successful:
        raise AssertionError(f"compile failed: {compiled.failure} {compiled.diagnostics}")
    generated = root / "Probe.c"
    generated.write_text(compiled.c_source, encoding="utf-8")

    def runner(command, **kwargs):
        flags = ["-O2"] if Path(command[0]).name in {"clang", "clang++"} else []
        return subprocess.run([command[0], *flags, *command[1:]], env=apple_environment(), **kwargs)

    binary = root / "probe"
    NativePlanBuilder(runner=runner).build(
        plan_path=plan,
        generated_c=generated,
        output=binary,
        cc="/usr/bin/clang",
        cxx="/usr/bin/clang++",
    )
    res = subprocess.run(
        [str(binary)],
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
        env={**os.environ, "BTRC_GUI_BACKGROUND": "1"},
    )
    assert res.returncode == 0, (res.returncode, res.stdout, res.stderr)
    assert "PASS_IMAGE_GALLERY_LIFECYCLE" in res.stdout, (res.stdout, res.stderr)


def test_image_gallery_cold_start_streaming_and_zero_shift_dismiss(native_project, native_compile):
    """Covers #352 (0 -> N cold-start streaming + micro-atlas growth) and #353 (pre-dismiss hook, stage-resize remap, and <=0.5 px landing)."""
    source, _sdk, _triple = native_project
    root = source.parent.parent
    (root / "btrc.toml").write_text('manifest-version = 1\n[package]\nname = "imageGalleryColdStartDismissE2E"\n')
    program = """import Library.Core.Collections.Vector;
import Library.Core.Math;
import Library.Core.Time.Timer;
import Library.GPU.GPUDevice;
import Library.Media.Image;
import Library.System.Concurrency.TaskScheduler;
import Library.Testing;
import Library.UI.Collections.ThumbnailGrid;
import Library.UI.Collections.ThumbnailGridView;
import Library.UI.Native;
import Library.UI.Native.App;
import Library.UI.Native.IApplication;
import Library.UI.Native.IContainer;
import Library.UI.Native.IGPUView;
import Library.UI.Native.IWindow;
import Library.UI.Native.ImageGallery;
import Library.UI.Native.ImageGrid;
import Library.UI.Native.ImageTileCache;
import Library.UI.Native.MediaPagerInteraction;

class OpenViewerAtPresent implements IApplicationWork {
	private ImageGallery _gallery;

	public OpenViewerAtPresent(ImageGallery gallery) { self._gallery = gallery; }

	public void run() { self._gallery.openViewer(0); }
}

class ColdStartSource implements IImageGridSource {
	public int count = 0;

	public ColdStartSource() {}

	public int itemCount() { return self.count; }
	public bool itemHasKnownAspectRatio(int index) { (void)index; return true; }
	public float itemAspectRatio(int index) { return (index % 2 == 0) ? 1.5f : 0.75f; }
	public bool itemDimmed(int index) { (void)index; return false; }
	public bool itemFlagged(int index) { (void)index; return false; }

	@blocking(io, gpuWait, threadWait, compute, spawn)
	public Image decodeItem(int index, int maxEdge) {
		int edge = maxEdge > 64 ? 64 : (maxEdge > 8 ? maxEdge : 8);
		var img = Image(edge, edge);
		img.fill(RGBA((index * 37) % 255, (index * 71) % 255, (index * 113) % 255, 255));
		return img;
	}

	public void onAspectRatioResolved(int index, float aspectRatio) {
		(void)index;
		(void)aspectRatio;
	}
}

class SidebarDismissHost implements IImageGallerySelectionHandler, IImageGalleryDismissHandler {
	private IGPUView _view;
	public bool sidebarVisible = true;
	public int dismissStartCalls = 0;
	public int gridModeCalls = 0;
	public int viewerModeCalls = 0;

	public SidebarDismissHost(IGPUView view) { self._view = view; }

	public void onActiveItemChanged(ImageGallery gallery, int itemIndex) {
		(void)gallery;
		(void)itemIndex;
	}

	public void onModeChanged(ImageGallery gallery, ImageGalleryMode mode) {
		(void)gallery;
		if (mode == GALLERY_MODE_VIEWER) {
			self.viewerModeCalls++;
			self.sidebarVisible = false;
			/* Collapse 276 pt left sidebar and add 22 pt viewer matte. */
			self._view.arrange(0.0, 22.0, 1280.0, 778.0);
		} else {
			self.gridModeCalls++;
			if (!self.sidebarVisible) {
				self.sidebarVisible = true;
				self._view.arrange(276.0, 0.0, 1004.0, 800.0);
			}
		}
	}

	public void onViewerDismissStarting(ImageGallery gallery) {
		self.dismissStartCalls++;
		if (!self.sidebarVisible) {
			self.sidebarVisible = true;
			/* Restore 276 pt left sidebar and remove 22 pt viewer matte before target measurement. */
			self._view.arrange(276.0, 0.0, 1004.0, 800.0);
			gallery.noteDismissStageShift(276.0, -22.0);
		}
	}
}

void expectNear(double a, double b, double tol, string label) {
	double d = Math.absDouble(a - b);
	Expect.isTrue(d <= tol, f"{label}: expected {b}, got {a} (diff={d} > {tol})");
}

void verifyPagerStageRemapMath() {
	var pager = MediaPagerInteraction();
	pager.open(0, 10, 1.5);
	double oldW = 2560.0;
	double oldH = 1556.0;
	double newW = 2008.0;
	double newH = 1600.0;
	double shiftX = 552.0;   // +276 pt at 2x
	double shiftY = -44.0;   // -22 pt at 2x
	// Simulate an interactive pull-down shrink state right before dismiss.
	pager.zoom = 0.62;
	pager.x = -80.0;
	pager.y = 140.0;
	var beforeG = pager.geometry(oldW, oldH);
	double beforeWinCenterX = 0.0 + oldW * 0.5 + pager.x;
	double beforeWinCenterY = 44.0 + oldH * 0.5 + pager.y;
	pager.remapForStageResize(oldW, oldH, newW, newH, shiftX, shiftY);
	var afterG = pager.geometry(newW, newH);
	double afterWinCenterX = shiftX + newW * 0.5 + pager.x;
	double afterWinCenterY = (44.0 + shiftY) + newH * 0.5 + pager.y;
	expectNear(afterG.width, beforeG.width, 0.001, "remapped photo width");
	expectNear(afterG.height, beforeG.height, 0.001, "remapped photo height");
	expectNear(afterWinCenterX, beforeWinCenterX, 0.001, "remapped photo window-space center X");
	expectNear(afterWinCenterY, beforeWinCenterY, 0.001, "remapped photo window-space center Y");

	// Also verify retargetDismiss updates endpoints when target rect shifts mid-flight.
	pager.setDismissTargetRect(100.0, 200.0, 300.0, 200.0);
	pager.beginDismiss(newW, newH, 1000.0);
	pager.setDismissTargetRect(420.0, 310.0, 240.0, 160.0);
	pager.retargetDismiss(newW, newH);
	var done = pager.tick(1500.0, newW, newH);
	Expect.isTrue(done.tag == PagerEvent.Dismissed, "retargeted dismiss completes cleanly");
	expectNear(newW * 0.5 + pager.x, 420.0 + 120.0, 0.01, "retargeted dismiss landing X");
	expectNear(newH * 0.5 + pager.y, 310.0 + 80.0, 0.01, "retargeted dismiss landing Y");
}

int main() {
	verifyPagerStageRemapMath();

	GUI.initialize();
	var window = GUI.createWindow("Cold Start & Zero Shift Dismiss", 1280.0, 800.0);
	var root = GUI.createContainer();
	var view = GUI.createGPUView(false);
	root.attach(view);
	window.attachRoot(root);
	view.arrange(276.0, 0.0, 1004.0, 800.0);
	window.show();

	var source = ColdStartSource();
	var opts = ImageGridOptions();
	opts.targetTileSize = 180.0f;
	opts.workerCount = 2;
	// Isolate the shader pause below from the visible decode class.
	var decodes = TaskScheduler(2, 0, 64, 1, true);
	opts.decodeScheduler = decodes;
	var gallery = ImageGallery(window, view, source, opts, true, false);
	var host = SidebarDismissHost(view);
	gallery.setSelectionHandler(host);
	gallery.setDismissHandler(host);

	// Hold the grid shader while the borrowed decode scheduler runs.
	var shared = TaskScheduler.shared();
	shared.setClassLimit(TASK_VISIBLE, 0);
	// 1. Frame 0 with itemCount() == 0: GPU initializes and MUST still create ImageTileStreamer (#352).
	for (int f = 0; f < 20 && gallery.grid() == null; f++) {
		gallery.renderNow();
		Timer.sleepMillis(5);
	}
	Expect.isTrue(gallery.grid() != null, "gallery initialized GPU grid on cold start");
	Expect.isTrue(gallery.streamer() != null, "cold-start gallery created ImageTileStreamer when itemCount == 0");

	// Verify ImageMicroAtlas.ensureCapacity grows safely past initial totalSlots.
	var micro = gallery.microAtlas();
	if (micro == null) { throw "micro atlas exists"; }
	int initialSlots = micro.totalSlots;
	Expect.isTrue(!micro.ensureCapacity(initialSlots), "ensureCapacity is no-op within capacity");
	Expect.isTrue(micro.ensureCapacity(initialSlots + 100), "ensureCapacity grows beyond initial slots");
	Expect.isTrue(micro.totalSlots >= initialSlots + 100, "micro atlas slot count grew");

	// A metadata refresh can replace the initial order before the grid
	// shader is ready. Discard old completions and dispatch the new window
	// without waiting for a drawable or repeating its decode on each tick.
	if (view.frameRenderer().device().supportsRenderPreparation()) {
		var streaming = gallery.streamer();
		var pendingGrid = gallery.grid();
		if (streaming == null || pendingGrid == null) { throw "pending grid and streamer available"; }
		source.count = 2;
		gallery.setVisibleOrder([0]);
		int seeded = streaming.totalSubmitted;
		Expect.isTrue(seeded == 1, "first order submitted its thumbnail");
		gallery.setVisibleOrder([1]);
		gallery.renderNow();
		Expect.isTrue(streaming.totalSubmitted == seeded + 1, "replacement order dispatched before shader readiness");
		for (int tick = 0; tick < 200 && gallery.visibleThumbLoadedCount() == 0; tick++) {
			gallery.renderNow();
			Timer.sleepMillis(5);
		}
		gallery.renderNow();
		Expect.isTrue(gallery.presentedFrames == 0ULL && gallery.visibleThumbLoadedCount() == 1, "replacement tile resident before first present");
		Expect.isTrue(gallery.thumbUploadedCount() == 1 && streaming.totalSubmitted == seeded + 1, "stale tile dropped and no duplicate submission");
		var rect = pendingGrid.lastVisibleRects.get(0);
		Expect.isTrue(pendingGrid.hitTest(rect.x + rect.width * 0.5f, rect.y + rect.height * 0.5f) == 1, "pending hit uses replacement order");
		Vector<int> empty = [];
		gallery.setVisibleOrder(empty);
	}
	shared.setClassLimit(TASK_VISIBLE, shared.cpuWorkerCount);

	// 2. Async catalog discovery arrives (0 -> 36 items) and calls setVisibleOrder (#352).
	source.count = 36;
	Vector<int> order = [];
	for (int i = 0; i < 36; i++) { order.push(i); }
	gallery.setVisibleOrder(order);

	for (int f = 0; f < 160; f++) {
		gallery.renderNow();
		if (gallery.thumbUploadedCount() >= 8 && gallery.visibleThumbLoadedCount() >= 8) { break; }
		Timer.sleepMillis(10);
	}
	Expect.isTrue(gallery.thumbUploadedCount() >= 8, f"cold-start 0->36 decoded and uploaded thumbnails (got {gallery.thumbUploadedCount()})");
	Expect.isTrue(gallery.visibleThumbLoadedCount() >= 8, f"cold-start visible tiles resident (got {gallery.visibleThumbLoadedCount()})");

	// 3. Test #353 interactive drag-to-dismiss with 276 pt sidebar collapse/restore + scroll restoration.
	var grid = gallery.grid();
	if (grid == null) { throw "grid available"; }
	float gridVw = (float)view.pixelWidth();
	float gridVh = (float)view.pixelHeight();
	float maxScroll = grid.maxScrollYFor(source, order, gridVw, gridVh);
	float savedScroll = maxScroll > 160.0f ? 160.0f : maxScroll * 0.5f;
	grid.scrollY = savedScroll;
	gallery.renderNow();
	int targetItem = grid.lastVisibleRects.length > 0 ? grid.lastVisibleRects.get(grid.lastVisibleRects.length / 2).itemIndex : 8;

	gallery.openViewer(targetItem);
	Expect.isTrue(!host.sidebarVisible, "host collapsed sidebar on openViewer");

	// Regression (#358): openViewer() MUST refresh _lastVw/_lastVh right after onModeChanged
	// collapses the 276 pt sidebar so an immediate viewer pinch before the next renderNow() is
	// never rescaled by syncViewportSize -> remapForStageResize.
	var noMods = AppKeyModifiers(false, false, false, false);
	Expect.isTrue(gallery.onMagnify(AppMagnifyEvent(0.0, 640.0, 400.0, APP_GESTURE_BEGAN, noMods)), "immediate magnify began");
	Expect.isTrue(gallery.onMagnify(AppMagnifyEvent(Math.log(2.0), 640.0, 400.0, APP_GESTURE_CHANGED, noMods)), "immediate magnify 2x");
	expectNear(gallery.viewerZoom(), 2.0, 0.02, "viewer zoom immediately after 2x magnify");
	gallery.renderNow();
	expectNear(gallery.viewerZoom(), 2.0, 0.02, "viewer zoom preserved across first renderNow after sidebar collapse (#358)");
	Expect.isTrue(gallery.onMagnify(AppMagnifyEvent(0.0, 640.0, 400.0, APP_GESTURE_ENDED, noMods)), "immediate magnify ended");

	// Also verify two-finger raw touches pinch immediately after openViewer() before renderNow() (#358).
	gallery.closeViewer();
	gallery.renderNow();
	gallery.openViewer(targetItem);
	Expect.isTrue(!host.sidebarVisible, "host collapsed sidebar on touch-pinch openViewer");
	Vector<AppTouch> tBegan = [
		AppTouch(1LL, APP_TOUCH_BEGAN, 0.40, 0.50, 40.0, 50.0),
		AppTouch(2LL, APP_TOUCH_BEGAN, 0.60, 0.50, 60.0, 50.0)
	];
	Vector<AppTouch> tMoved = [
		AppTouch(1LL, APP_TOUCH_MOVED, 0.30, 0.50, 30.0, 50.0),
		AppTouch(2LL, APP_TOUCH_MOVED, 0.70, 0.50, 70.0, 50.0)
	];
	Vector<AppTouch> tEnded = [
		AppTouch(1LL, APP_TOUCH_ENDED, 0.30, 0.50, 30.0, 50.0),
		AppTouch(2LL, APP_TOUCH_ENDED, 0.70, 0.50, 70.0, 50.0)
	];
	Expect.isTrue(gallery.touches(AppTouchEvent(1.000, tBegan, 100.0, 100.0, noMods)), "immediate touch pinch began");
	Expect.isTrue(gallery.touches(AppTouchEvent(1.016, tMoved, 100.0, 100.0, noMods)), "immediate touch pinch 2x");
	double zoomBeforeFrame = gallery.viewerZoom();
	Expect.isTrue(zoomBeforeFrame > 1.85 && zoomBeforeFrame < 2.15, f"touch pinch reached ~2x (got {zoomBeforeFrame})");
	gallery.renderNow();
	expectNear(gallery.viewerZoom(), zoomBeforeFrame, 0.02, "touch pinch zoom preserved across first renderNow (#358)");
	Expect.isTrue(gallery.touches(AppTouchEvent(1.032, tEnded, 100.0, 100.0, noMods)), "immediate touch pinch ended");

	// Re-open fitted for the #353 interactive drag-to-dismiss check.
	gallery.closeViewer();
	gallery.renderNow();
	gallery.openViewer(targetItem);
	Expect.isTrue(!host.sidebarVisible, "host collapsed sidebar on drag-to-dismiss openViewer");
	gallery.renderNow();

	// Drive a pointer pull-down drag past dismiss threshold -> release triggers dismissViewer().
	Expect.isTrue(gallery.onPointer(AppPointerEvent(APP_POINTER_PRESSED, APP_POINTER_BUTTON_PRIMARY, 640.0, 220.0, noMods)), "pointer down");
	Expect.isTrue(gallery.onPointer(AppPointerEvent(APP_POINTER_DRAGGED, APP_POINTER_BUTTON_PRIMARY, 640.0, 320.0, noMods)), "pointer drag 1");
	Expect.isTrue(gallery.onPointer(AppPointerEvent(APP_POINTER_DRAGGED, APP_POINTER_BUTTON_PRIMARY, 640.0, 520.0, noMods)), "pointer drag 2");
	Expect.isTrue(gallery.onPointer(AppPointerEvent(APP_POINTER_RELEASED, APP_POINTER_BUTTON_PRIMARY, 640.0, 520.0, noMods)), "pointer release");

	Expect.isTrue(host.dismissStartCalls == 1, f"onViewerDismissStarting called once on drag-to-dismiss (got {host.dismissStartCalls})");
	Expect.isTrue(host.sidebarVisible, "sidebar restored before dismiss target measurement");
	var dragTarget = gallery.dismissTargetRect();
	if (dragTarget == null) { throw "dismissTargetRect populated on drag-to-dismiss"; }

	// Complete dismiss and compare dismissTargetRect against final post-dismiss grid cell rect.
	gallery.closeViewer();
	gallery.renderNow();
	var postDragRect = grid.screenRectForItem(targetItem, source, order, (float)view.pixelWidth(), (float)view.pixelHeight());
	if (postDragRect == null) { throw "post-dismiss grid cell rect available"; }
	expectNear((double)dragTarget.x, (double)postDragRect.x, 0.5, "drag-to-dismiss target X vs grid cell X");
	expectNear((double)dragTarget.y, (double)postDragRect.y, 0.5, "drag-to-dismiss target Y vs grid cell Y");
	expectNear((double)dragTarget.width, (double)postDragRect.width, 0.5, "drag-to-dismiss target W vs grid cell W");
	expectNear((double)dragTarget.height, (double)postDragRect.height, 0.5, "drag-to-dismiss target H vs grid cell H");
	expectNear((double)grid.scrollY, (double)savedScroll, 0.5, "grid scrollY restored after drag-to-dismiss");

	// 4. Test #353 programmatic/Escape dismissViewer() with sidebar collapse/restore.
	gallery.openViewer(targetItem);
	Expect.isTrue(!host.sidebarVisible, "host collapsed sidebar on second openViewer");
	gallery.renderNow();
	gallery.dismissViewer();
	// Second call while closing must be idempotent and not double-invoke onViewerDismissStarting.
	gallery.dismissViewer();
	Expect.isTrue(host.dismissStartCalls == 2, f"onViewerDismissStarting called once for programmatic dismiss (got {host.dismissStartCalls})");
	var progTarget = gallery.dismissTargetRect();
	if (progTarget == null) { throw "dismissTargetRect populated on programmatic dismiss"; }
	gallery.closeViewer();
	gallery.renderNow();
	var postProgRect = grid.screenRectForItem(targetItem, source, order, (float)view.pixelWidth(), (float)view.pixelHeight());
	if (postProgRect == null) { throw "post-programmatic-dismiss grid cell rect available"; }
	expectNear((double)progTarget.x, (double)postProgRect.x, 0.5, "programmatic dismiss target X vs grid cell X");
	expectNear((double)progTarget.y, (double)postProgRect.y, 0.5, "programmatic dismiss target Y vs grid cell Y");
	expectNear((double)progTarget.width, (double)postProgRect.width, 0.5, "programmatic dismiss target W vs grid cell W");
	expectNear((double)progTarget.height, (double)postProgRect.height, 0.5, "programmatic dismiss target H vs grid cell H");

	gallery.close();

	Expect.isTrue(!decodes.isClosed && decodes.freeTasks == 64, "gallery releases only its own client");
	opts.decodeScheduler = null;
	decodes.close();

	// The replacement renderer must lay out and accept a resize before
	// either pipeline is allowed to run. Its first draw needs no atlas shader.
	shared.setClassLimit(TASK_VISIBLE, 0);
	shared.setClassLimit(TASK_NEAR, 0);
	var settings = ThumbnailGridOptions();
	settings.focusSize = 64;
	settings.workers = 1;
	for (int tier = 0; tier < settings.tierCapacities.length; tier++) { settings.tierCapacities[tier] = 32; }
	var attached = ImageGallery(window, view, source, opts, false);
	ThumbnailGridView.attachToGallery(attached, settings);
	attached.renderNow();
	var rendererDevice = view.frameRenderer().device();
	if (rendererDevice.backend() == GPU_BACKEND_METAL) {
		Expect.isTrue(rendererDevice.supportsRenderPreparation(), "Metal provider opted into worker preparation");
		Expect.isTrue(window.isDisplayFrameActive(), "renderNow requested another tick for the suspended renderer");
		Expect.isTrue(attached.presentedFrames == 0ULL, "pending thumbnail pipeline withheld its drawable");
		Expect.isTrue(attached.visibleTileCount() > 0, "pending thumbnail grid has hit targets");
		int free = shared.freeTasks;
		view.arrange(0.0, 0.0, 900.0, 650.0);
		attached.renderNow();
		Expect.isTrue(shared.freeTasks == free, "same-format resize reused both queued pipelines");
	}
	shared.setClassLimit(TASK_VISIBLE, shared.cpuWorkerCount);
	shared.setClassLimit(TASK_NEAR, shared.cpuWorkerCount);
	for (int frame = 0; frame < 300 && (attached.presentedFrames == 0ULL || attached.visibleThumbLoadedCount() == 0); frame++) {
		attached.renderNow();
		Timer.sleepMillis(5);
	}
	Expect.isTrue(attached.presentedFrames > 0ULL && attached.visibleThumbLoadedCount() > 0, "attached grid presented decoded thumbnails");
	// A callback changes the required pipeline after acquiring a drawable.
	// A one-shot capture belongs to the next draw, even across this retry.
	if (rendererDevice.supportsRenderPreparation()) {
		shared.setClassLimit(TASK_VISIBLE, 0);
		var presented = attached.presentedFrames;
		window.setDisplayFrameActive(false);
		view.requestCapture();
		attached.requestBeforePresent(OpenViewerAtPresent(attached));
		for (int tick = 0; tick < 100 && attached.mode == GALLERY_MODE_GRID; tick++) {
			attached.renderNow();
			Timer.sleepMillis(5);
		}
		Expect.isTrue(attached.mode == GALLERY_MODE_VIEWER && attached.presentedFrames == presented, "viewer deferred its draw");
		Expect.isTrue(window.isDisplayFrameActive(), "discarded draw still requests another tick");
		Expect.isTrue(view.frameRenderer().captureEnabled(), "discarded draw kept the capture request");
		shared.setClassLimit(TASK_VISIBLE, shared.cpuWorkerCount);
		for (int tick = 0; tick < 300 && attached.presentedFrames == presented; tick++) {
			attached.renderNow();
			Timer.sleepMillis(5);
		}
		Expect.isTrue(attached.presentedFrames > presented && !view.frameRenderer().captureEnabled(), "viewer draw consumed capture once");
	}
	attached.close();
	window.close();
	GUI.close();
	print(f"PASS_COLD_START_AND_ZERO_SHIFT_DISMISS (thumbs={gallery.thumbUploadedCount()}, target={dragTarget.x},{dragTarget.y},{dragTarget.width}x{dragTarget.height})\\n");
	return 0;
}
"""
    source.write_text(program, encoding="utf-8")
    plan = root / "Probe.link.json"
    compiled = native_compile(source, plan_path=plan)
    if not compiled.successful:
        raise AssertionError(f"compile failed: {compiled.failure} {compiled.diagnostics}")
    generated = root / "Probe.c"
    generated.write_text(compiled.c_source, encoding="utf-8")

    def runner(command, **kwargs):
        flags = ["-O2"] if Path(command[0]).name in {"clang", "clang++"} else []
        return subprocess.run([command[0], *flags, *command[1:]], env=apple_environment(), **kwargs)

    binary = root / "probe"
    NativePlanBuilder(runner=runner).build(
        plan_path=plan,
        generated_c=generated,
        output=binary,
        cc="/usr/bin/clang",
        cxx="/usr/bin/clang++",
    )
    res = subprocess.run(
        [str(binary)],
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
        env={**os.environ, "BTRC_GUI_BACKGROUND": "1"},
    )
    assert res.returncode == 0, (res.returncode, res.stdout, res.stderr)
    assert "PASS_COLD_START_AND_ZERO_SHIFT_DISMISS" in res.stdout, (res.stdout, res.stderr)


def test_image_gallery_backdrop_reveal_and_mid_drag_stage_shift(native_project, native_compile):
    """Covers #371: frame-1 viewer backdrop reveal across all 4 dismiss gestures, zero-pop mid-drag stage shift, cancel settle hide, and 0 px grid shift."""
    source, _sdk, _triple = native_project
    root = source.parent.parent
    (root / "btrc.toml").write_text('manifest-version = 1\n[package]\nname = "imageGalleryBackdropRevealE2E"\n')
    program = """import Library.Core.Collections.Vector;
import Library.Core.Math;
import Library.Core.Time.Timer;
import Library.Media.Image;
import Library.Testing;
import Library.UI.Native;
import Library.UI.Native.App;
import Library.UI.Native.IApplication;
import Library.UI.Native.IContainer;
import Library.UI.Native.IGPUView;
import Library.UI.Native.IWindow;
import Library.UI.Native.ImageGallery;
import Library.UI.Native.ImageGrid;
import Library.UI.Native.ImageTileCache;
import Library.UI.Native.MediaPagerInteraction;

class RevealTestSource implements IImageGridSource {
	public int count = 36;

	public RevealTestSource() {}

	public int itemCount() { return self.count; }
	public bool itemHasKnownAspectRatio(int index) { (void)index; return true; }
	public float itemAspectRatio(int index) { return (index % 2 == 0) ? 1.5f : 0.75f; }
	public bool itemDimmed(int index) { (void)index; return false; }
	public bool itemFlagged(int index) { (void)index; return false; }

	@blocking(io, gpuWait, threadWait, compute, spawn)
	public Image decodeItem(int index, int maxEdge) {
		int edge = maxEdge > 64 ? 64 : (maxEdge > 8 ? maxEdge : 8);
		var img = Image(edge, edge);
		img.fill(RGBA((index * 37) % 255, (index * 71) % 255, (index * 113) % 255, 255));
		return img;
	}

	public void onAspectRatioResolved(int index, float aspectRatio) {
		(void)index;
		(void)aspectRatio;
	}
}

class SidebarBackdropHost implements IImageGallerySelectionHandler, IImageGalleryBackdropRevealHandler, IImageGalleryDismissHandler {
	private IGPUView _view;
	public bool sidebarVisible = true;
	public double gpuOriginX = 256.0;
	public double gpuOriginY = 0.0;
	public int revealTrueCalls = 0;
	public int revealFalseCalls = 0;
	public int dismissStartCalls = 0;

	public SidebarBackdropHost(IGPUView view) { self._view = view; }

	public void onActiveItemChanged(ImageGallery gallery, int itemIndex) {
		(void)gallery;
		(void)itemIndex;
	}

	private void applyChrome(ImageGallery gallery, bool showSidebar, bool notifyShift) {
		if (self.sidebarVisible == showSidebar) { return; }
		double oldX = self.gpuOriginX;
		double oldY = self.gpuOriginY;
		self.sidebarVisible = showSidebar;
		if (showSidebar) {
			self.gpuOriginX = 256.0;
			self.gpuOriginY = 0.0;
			self._view.arrange(256.0, 0.0, 1024.0, 800.0);
		} else {
			self.gpuOriginX = 0.0;
			self.gpuOriginY = 22.0;
			self._view.arrange(0.0, 22.0, 1280.0, 778.0);
		}
		if (notifyShift) {
			gallery.noteDismissStageShift(self.gpuOriginX - oldX, self.gpuOriginY - oldY);
		}
	}

	public void onModeChanged(ImageGallery gallery, ImageGalleryMode mode) {
		if (mode == GALLERY_MODE_VIEWER) {
			self.applyChrome(gallery, false, false);
		} else {
			self.applyChrome(gallery, true, false);
		}
	}

	public void onViewerBackdropRevealChanged(ImageGallery gallery, bool revealed) {
		if (revealed) {
			self.revealTrueCalls++;
			self.applyChrome(gallery, true, true);
		} else {
			self.revealFalseCalls++;
			self.applyChrome(gallery, false, true);
		}
	}

	public void onViewerDismissStarting(ImageGallery gallery) {
		self.dismissStartCalls++;
		self.applyChrome(gallery, true, true);
	}
}

void expectNear(double a, double b, double tol, string label) {
	double d = Math.absDouble(a - b);
	Expect.isTrue(d <= tol, f"{label}: expected {b}, got {a} (diff={d} > {tol})");
}

void verifyMidDragStageShiftMath() {
	double oldW = 2560.0;
	double oldH = 1556.0;
	double newW = 2048.0;
	double newH = 1600.0;
	double shiftX = 512.0;   // +256 pt left sidebar at 2x
	double shiftY = -44.0;   // -22 pt viewer matte at 2x

	// 1. Mouse click-and-drag pull mid-drag stage shift + next move continuity.
	var pager = MediaPagerInteraction();
	pager.open(0, 10, 1.5);
	pager.pointerDown(1200.0, 420.0, oldW, oldH, 100.0);
	pager.pointerMove(1200.0, 500.0, oldW, oldH, 116.0);
	Expect.isTrue(pager.pullDistance() > 70.0, "mouse pullDistance active after drag");
	Expect.isTrue(pager.shade < 0.999, "mouse pull lowers shade on frame 1");
	var beforeG = pager.geometry(oldW, oldH);
	double beforeWinCX = 0.0 + oldW * 0.5 + pager.x;
	double beforeWinCY = 44.0 + oldH * 0.5 + pager.y;
	double beforeShade = pager.shade;

	pager.remapForStageResize(oldW, oldH, newW, newH, shiftX, shiftY);
	var afterG = pager.geometry(newW, newH);
	double afterWinCX = shiftX + newW * 0.5 + pager.x;
	double afterWinCY = (44.0 + shiftY) + newH * 0.5 + pager.y;
	expectNear(afterG.width, beforeG.width, 0.01, "mouse pull remapped width");
	expectNear(afterG.height, beforeG.height, 0.01, "mouse pull remapped height");
	expectNear(afterWinCX, beforeWinCX, 0.01, "mouse pull remapped window center X");
	expectNear(afterWinCY, beforeWinCY, 0.01, "mouse pull remapped window center Y");
	expectNear(pager.shade, beforeShade, 0.001, "mouse pull remapped shade");

	// Next pointerMove in NEW view coords for physical delta (+40, +120) must have 0.0 px jump.
	double pullBeforeNext = pager.pullDistance();
	pager.pointerMove(1200.0 - shiftX + 40.0, 500.0 - shiftY + 120.0, newW, newH, 132.0);
	expectNear(pager.pullDistance() - pullBeforeNext, 120.0, 0.01, "next pointerMove pull delta has 0 px jump");
	double nextWinCX = shiftX + newW * 0.5 + pager.x;
	Expect.isTrue(Math.absDouble(nextWinCX - beforeWinCX) < 120.0, f"next pointerMove did not jump horizontally (before={beforeWinCX}, next={nextWinCX})");

	// 2. Drag started near left edge (under where sidebar appears -> negative stageX after shift).
	var leftPager = MediaPagerInteraction();
	leftPager.open(0, 10, 1.5);
	leftPager.pointerDown(200.0, 420.0, oldW, oldH, 100.0);
	leftPager.pointerMove(200.0, 500.0, oldW, oldH, 116.0);
	double leftBeforeCX = oldW * 0.5 + leftPager.x;
	leftPager.remapForStageResize(oldW, oldH, newW, newH, shiftX, shiftY);
	expectNear(shiftX + newW * 0.5 + leftPager.x, leftBeforeCX, 0.01, "left-edge pull remapped center X");
	leftPager.pointerMove(200.0 - shiftX, 500.0 - shiftY + 40.0, newW, newH, 132.0);
	double leftAfterMoveCX = shiftX + newW * 0.5 + leftPager.x;
	Expect.isTrue(Math.absDouble(leftAfterMoveCX - leftBeforeCX) < 80.0, f"dragging over sidebar stayed continuous (before={leftBeforeCX}, after={leftAfterMoveCX})");

	// 3. Cancel settle returns to full-window fitted rect, then reverse remap lands at exact (1.0, 0, 0).
	var cancelPager = MediaPagerInteraction();
	cancelPager.open(0, 10, 1.5);
	cancelPager.pointerDown(1200.0, 420.0, oldW, oldH, 100.0);
	cancelPager.pointerMove(1200.0, 460.0, oldW, oldH, 116.0);
	cancelPager.remapForStageResize(oldW, oldH, newW, newH, shiftX, shiftY);
	Expect.isFalse(cancelPager.pointerUp(newW, newH, 132.0, false), "small pull release is not tap");
	Expect.isFalse(cancelPager.isDismissPending(), "small pull cancels instead of dismissing");
	Expect.isTrue(cancelPager.animating, "cancel starts settle animation");
	cancelPager.tick(220.0, newW, newH);
	Expect.isTrue(cancelPager.animating && cancelPager.shade < 0.999, "mid-settle remains animating and translucent");
	cancelPager.tick(400.0, newW, newH);
	Expect.isFalse(cancelPager.animating, "cancel settle completes");
	Expect.isTrue(cancelPager.shade >= 0.999, "cancel settle restores opaque shade");
	cancelPager.remapForStageResize(newW, newH, oldW, oldH, -shiftX, -shiftY);
	cancelPager.finishBackdropHide(oldW, oldH, true);
	expectNear(cancelPager.zoom, 1.0, 0.001, "post-cancel hide zoom");
	expectNear(cancelPager.x, 0.0, 0.01, "post-cancel hide x");
	expectNear(cancelPager.y, 0.0, 0.01, "post-cancel hide y");

	// 4. Trackpad two-finger scroll pull mid-drag stage shift.
	var scrollPager = MediaPagerInteraction();
	scrollPager.open(0, 10, 1.5);
	scrollPager.scroll(AppScrollEvent(0.0, 0.0, 600.0, 300.0, true, APP_SCROLL_BEGAN, APP_SCROLL_NONE, null), 2.0, oldW, oldH, 100.0);
	scrollPager.scroll(AppScrollEvent(0.0, 35.0, 600.0, 300.0, true, APP_SCROLL_CHANGED, APP_SCROLL_NONE, null), 2.0, oldW, oldH, 116.0);
	Expect.isTrue(scrollPager.pullDistance() > 60.0 && scrollPager.shade < 0.999, "scroll pull active on frame 1");
	var sbG = scrollPager.geometry(oldW, oldH);
	double sbCX = oldW * 0.5 + scrollPager.x;
	double sbCY = 44.0 + oldH * 0.5 + scrollPager.y;
	scrollPager.remapForStageResize(oldW, oldH, newW, newH, shiftX, shiftY);
	var saG = scrollPager.geometry(newW, newH);
	expectNear(saG.width, sbG.width, 0.01, "scroll pull remapped width");
	expectNear(shiftX + newW * 0.5 + scrollPager.x, sbCX, 0.01, "scroll pull remapped X");
	expectNear((44.0 + shiftY) + newH * 0.5 + scrollPager.y, sbCY, 0.01, "scroll pull remapped Y");
	double scrollPullBefore = scrollPager.pullDistance();
	scrollPager.scroll(AppScrollEvent(0.0, 40.0, 600.0 - 256.0, 300.0 + 22.0, true, APP_SCROLL_CHANGED, APP_SCROLL_NONE, null), 2.0, newW, newH, 132.0);
	expectNear(scrollPager.pullDistance() - scrollPullBefore, 80.0, 0.01, "next scroll pull delta exact");

	// 5. Direct two-finger touch pull mid-drag stage shift.
	var touchPager = MediaPagerInteraction();
	touchPager.open(0, 10, 1.5);
	Vector<AppTouch> dt0 = [
		AppTouch(1LL, APP_TOUCH_BEGAN, 0.4, 0.3, 550.0, 260.0, APP_TOUCH_DIRECT),
		AppTouch(2LL, APP_TOUCH_BEGAN, 0.6, 0.3, 650.0, 260.0, APP_TOUCH_DIRECT)
	];
	Vector<AppTouch> dt1 = [
		AppTouch(1LL, APP_TOUCH_MOVED, 0.4, 0.35, 550.0, 300.0, APP_TOUCH_DIRECT),
		AppTouch(2LL, APP_TOUCH_MOVED, 0.6, 0.35, 650.0, 300.0, APP_TOUCH_DIRECT)
	];
	touchPager.touches(AppTouchEvent(1.0, dt0, 1280.0, 778.0), 2.0, oldW, oldH, 1200.0, 520.0, 100.0);
	touchPager.touches(AppTouchEvent(1.016, dt1, 1280.0, 778.0), 2.0, oldW, oldH, 1200.0, 600.0, 116.0);
	Expect.isTrue(touchPager.pullDistance() > 70.0 && touchPager.shade < 0.999, "direct touch pull active on frame 1");
	double tbCX = oldW * 0.5 + touchPager.x;
	touchPager.remapForStageResize(oldW, oldH, newW, newH, shiftX, shiftY);
	expectNear(shiftX + newW * 0.5 + touchPager.x, tbCX, 0.01, "direct touch pull remapped X");
	double touchPullBefore = touchPager.pullDistance();
	Vector<AppTouch> dt2 = [
		AppTouch(1LL, APP_TOUCH_MOVED, 0.4, 0.4, 550.0 - 256.0, 300.0 + 22.0 + 30.0, APP_TOUCH_DIRECT),
		AppTouch(2LL, APP_TOUCH_MOVED, 0.6, 0.4, 650.0 - 256.0, 300.0 + 22.0 + 30.0, APP_TOUCH_DIRECT)
	];
	touchPager.touches(AppTouchEvent(1.032, dt2, 1024.0, 800.0), 2.0, newW, newH, 688.0, 704.0, 132.0);
	expectNear(touchPager.pullDistance() - touchPullBefore, 60.0, 0.01, "next direct touch pull delta has 0 px jump");

	// 6. Pinch-out mid-gesture stage shift preserves shade & physical dismiss threshold.
	var pinchPager = MediaPagerInteraction();
	pinchPager.open(0, 10, 1.5);
	var noMods = AppKeyModifiers(false, false, false, false);
	pinchPager.magnify(AppMagnifyEvent(0.0, 640.0, 389.0, APP_GESTURE_BEGAN, noMods), 2.0, oldW, oldH, 100.0);
	pinchPager.magnify(AppMagnifyEvent(Math.log(0.86), 640.0, 389.0, APP_GESTURE_CHANGED, noMods), 2.0, oldW, oldH, 116.0);
	Expect.isTrue(pinchPager.shade < 0.999, "pinch-out lowers shade on frame 1");
	var pbG = pinchPager.geometry(oldW, oldH);
	double pbShade = pinchPager.shade;
	pinchPager.remapForStageResize(oldW, oldH, newW, newH, shiftX, shiftY);
	var paG = pinchPager.geometry(newW, newH);
	expectNear(paG.width, pbG.width, 0.01, "pinch-out remapped width");
	expectNear(pinchPager.shade, pbShade, 0.001, "pinch-out remapped shade does not snap back to opaque");
	pinchPager.magnify(AppMagnifyEvent(Math.log(0.85), 640.0 - 256.0, 389.0 + 22.0, APP_GESTURE_ENDED, noMods), 2.0, newW, newH, 132.0);
	Expect.isTrue(pinchPager.isDismissPending(), "pinch-out below 0.78 effective zoom triggers dismiss even on narrower stage");
}

void settleGalleryFrames(ImageGallery gallery, int maxSteps) {
	for (int i = 0; i < maxSteps; i++) {
		gallery.renderNow();
		if (!gallery.isViewerBackdropRevealed()) { break; }
		Timer.sleepMillis(18);
	}
}

void renderUntilPresented(ImageGallery gallery) {
	int before = gallery.presentedFrames;
	for (int i = 0; i < 40 && gallery.presentedFrames == before; i++) {
		gallery.renderNow();
		if (gallery.presentedFrames > before) { break; }
		Timer.sleepMillis(5);
	}
	Expect.isTrue(gallery.presentedFrames > before, "gallery presented a frame");
}

int main() {
	verifyMidDragStageShiftMath();

	GUI.initialize();
	var window = GUI.createWindow("Backdrop Reveal & Zero Shift", 1280.0, 800.0);
	var root = GUI.createContainer();
	var view = GUI.createGPUView(false);
	root.attach(view);
	window.attachRoot(root);
	view.arrange(256.0, 0.0, 1024.0, 800.0);
	window.show();

	var source = RevealTestSource();
	var opts = ImageGridOptions();
	opts.targetTileSize = 180.0f;
	opts.workerCount = 2;
	var gallery = ImageGallery(window, view, source, opts, false, false);
	var host = SidebarBackdropHost(view);
	gallery.setSelectionHandler(host);
	gallery.setBackdropRevealHandler(host);
	gallery.setDismissHandler(host);

	Vector<int> order = [];
	for (int i = 0; i < 36; i++) { order.push(i); }
	gallery.setVisibleOrder(order);

	for (int f = 0; f < 20 && gallery.grid() == null; f++) {
		gallery.renderNow();
		Timer.sleepMillis(5);
	}
	var grid = gallery.grid();
	if (grid == null) { throw "grid initialized"; }
	float gridVw = (float)view.pixelWidth();
	float gridVh = (float)view.pixelHeight();
	float maxScroll = grid.maxScrollYFor(source, order, gridVw, gridVh);
	float savedScroll = maxScroll > 150.0f ? 150.0f : maxScroll * 0.5f;
	grid.scrollY = savedScroll;
	gallery.renderNow();
	int targetItem = grid.lastVisibleRects.length > 0 ? grid.lastVisibleRects.get(grid.lastVisibleRects.length / 2).itemIndex : 8;
	var noMods = AppKeyModifiers(false, false, false, false);

	// 1. Mouse drag-down: backdrop reveals on frame 1 (BEFORE release), zero photo jump, 0 px tile shift.
	gallery.openViewer(targetItem);
	renderUntilPresented(gallery);
	Expect.isFalse(host.sidebarVisible, "sidebar collapsed on openViewer");
	Expect.isFalse(gallery.isViewerBackdropRevealed(), "backdrop hidden when opaque");
	Expect.isTrue(grid.lastViewerPhotoW > 100.0f && grid.lastViewerPhotoH > 100.0f, f"initial viewer photo rendered (got {grid.lastViewerPhotoW}x{grid.lastViewerPhotoH})");
	double scale = view.backingScale();
	if (scale < 1.0) { scale = 1.0; }
	double initWinCX = host.gpuOriginX * scale + (double)grid.lastViewerPhotoX + (double)grid.lastViewerPhotoW * 0.5;
	double initPhotoW = (double)grid.lastViewerPhotoW;

	Expect.isTrue(gallery.onPointer(AppPointerEvent(APP_POINTER_PRESSED, APP_POINTER_BUTTON_PRIMARY, 640.0, 240.0, noMods)), "mouse press");
	Expect.isFalse(gallery.isViewerBackdropRevealed(), "press alone does not reveal backdrop");
	Expect.isTrue(gallery.onPointer(AppPointerEvent(APP_POINTER_DRAGGED, APP_POINTER_BUTTON_PRIMARY, 640.0, 280.0, noMods)), "mouse drag frame 1");

	Expect.intEq(host.revealTrueCalls, 1, "onViewerBackdropRevealChanged(true) fired on frame 1 of mouse drag");
	Expect.intEq(host.revealFalseCalls, 0, "reveal false not fired during drag");
	Expect.intEq(host.dismissStartCalls, 0, "dismiss handler not fired before release");
	Expect.isTrue(host.sidebarVisible, "sidebar visible during drag before release");
	Expect.isTrue(gallery.isViewerBackdropRevealed(), "isViewerBackdropRevealed true during drag");
	Expect.isTrue(gallery.viewerPullOffset() > 0.0, f"viewerPullOffset > 0 during drag (got {gallery.viewerPullOffset()})");

	var midDragTile = grid.screenRectForItem(targetItem, source, order, (float)view.pixelWidth(), (float)view.pixelHeight());
	if (midDragTile == null) { throw "mid-drag tile rect available"; }
	renderUntilPresented(gallery);
	Expect.isTrue((double)grid.lastViewerPhotoW > 100.0 && (double)grid.lastViewerPhotoW < initPhotoW, f"photo shrank smoothly on drag frame 1 (init={initPhotoW}, mid={grid.lastViewerPhotoW})");
	double midWinCX = host.gpuOriginX * scale + (double)grid.lastViewerPhotoX + (double)grid.lastViewerPhotoW * 0.5;
	expectNear(midWinCX, initWinCX, 1.5, "rendered photo center X continuous across frame-1 sidebar reveal");

	// Continue drag in shifted stage coordinates (640 - 256 = 384, 280 + 22 + 220 = 522).
	double pullBeforeMove2 = gallery.viewerPullOffset();
	Expect.isTrue(gallery.onPointer(AppPointerEvent(APP_POINTER_DRAGGED, APP_POINTER_BUTTON_PRIMARY, 384.0, 522.0, noMods)), "mouse drag frame 2");
	Expect.intEq(host.revealTrueCalls, 1, "reveal true not re-fired on continued drag");
	Expect.isTrue(gallery.viewerPullOffset() > pullBeforeMove2 + 100.0, "continued drag advances pull smoothly");
	renderUntilPresented(gallery);
	double midWinCX2 = host.gpuOriginX * scale + (double)grid.lastViewerPhotoX + (double)grid.lastViewerPhotoW * 0.5;
	expectNear(midWinCX2, initWinCX, 1.5, "continued straight-down drag has zero horizontal jump");

	// Release past threshold -> dismiss lands on exact mid-drag tile rect with 0 px shift.
	Expect.isTrue(gallery.onPointer(AppPointerEvent(APP_POINTER_RELEASED, APP_POINTER_BUTTON_PRIMARY, 384.0, 522.0, noMods)), "mouse release dismiss");
	Expect.intEq(host.revealTrueCalls, 1, "release does not double-fire reveal true");
	Expect.intEq(host.dismissStartCalls, 1, "dismiss handler invoked once on release");
	var dismissTarget = gallery.dismissTargetRect();
	if (dismissTarget == null) { throw "dismissTargetRect set"; }
	expectNear((double)dismissTarget.x, (double)midDragTile.x, 0.5, "dismissTarget.x == midDragTile.x");
	expectNear((double)dismissTarget.y, (double)midDragTile.y, 0.5, "dismissTarget.y == midDragTile.y");
	expectNear((double)dismissTarget.width, (double)midDragTile.width, 0.5, "dismissTarget.width == midDragTile.width");
	expectNear((double)dismissTarget.height, (double)midDragTile.height, 0.5, "dismissTarget.height == midDragTile.height");

	gallery.closeViewer();
	gallery.renderNow();
	var postDismissTile = grid.screenRectForItem(targetItem, source, order, (float)view.pixelWidth(), (float)view.pixelHeight());
	if (postDismissTile == null) { throw "post-dismiss tile rect available"; }
	expectNear((double)postDismissTile.x, (double)midDragTile.x, 0.5, "postDismissTile.x == midDragTile.x");
	expectNear((double)postDismissTile.y, (double)midDragTile.y, 0.5, "postDismissTile.y == midDragTile.y");
	expectNear((double)postDismissTile.width, (double)midDragTile.width, 0.5, "postDismissTile.width == midDragTile.width");
	expectNear((double)postDismissTile.height, (double)midDragTile.height, 0.5, "postDismissTile.height == midDragTile.height");

	// 2. Cancelled mouse pull-down: reveal(false) fires ONLY after settle returns to opaque.
	gallery.openViewer(targetItem);
	renderUntilPresented(gallery);
	Expect.isTrue(gallery.onPointer(AppPointerEvent(APP_POINTER_PRESSED, APP_POINTER_BUTTON_PRIMARY, 640.0, 240.0, noMods)), "cancel press");
	Expect.isTrue(gallery.onPointer(AppPointerEvent(APP_POINTER_DRAGGED, APP_POINTER_BUTTON_PRIMARY, 640.0, 265.0, noMods)), "cancel small drag");
	Expect.intEq(host.revealTrueCalls, 2, "cancel drag revealed backdrop on frame 1");
	/* Pause briefly before releasing so velocity projection treats this as a slow cancel, not a flick. */
	Timer.sleepMillis(130);
	Expect.isTrue(gallery.onPointer(AppPointerEvent(APP_POINTER_RELEASED, APP_POINTER_BUTTON_PRIMARY, 384.0, 287.0, noMods)), "cancel release");
	Expect.intEq(host.dismissStartCalls, 1, "cancel release did not dismiss");
	Expect.intEq(host.revealFalseCalls, 0, "reveal(false) does not fire before cancel settle completes");
	Expect.isTrue(gallery.isViewerBackdropRevealed(), "backdrop stays revealed during cancel settle");
	settleGalleryFrames(gallery, 40);
	Expect.intEq(host.revealFalseCalls, 1, "reveal(false) fired once after cancel settled to opaque");
	Expect.isFalse(gallery.isViewerBackdropRevealed(), "backdrop hidden after cancel settle");
	Expect.isFalse(host.sidebarVisible, "sidebar re-collapsed after cancel settle");
	expectNear(gallery.viewerZoom(), 1.0, 0.01, "viewerZoom reset to 1.0 after cancel settle");
	expectNear(gallery.viewerPullOffset(), 0.0, 0.5, "viewerPullOffset reset to 0 after cancel settle");

	// 3. Trackpad scroll-down reveals on frame 1 (before APP_SCROLL_ENDED), hides after cancel settle.
	Expect.isTrue(gallery.onScroll(AppScrollEvent(0.0, 0.0, 640.0, 300.0, true, APP_SCROLL_BEGAN, APP_SCROLL_NONE, noMods)), "scroll began");
	Expect.isTrue(gallery.onScroll(AppScrollEvent(0.0, 30.0, 640.0, 300.0, true, APP_SCROLL_CHANGED, APP_SCROLL_NONE, noMods)), "scroll down frame 1");
	Expect.intEq(host.revealTrueCalls, 3, "trackpad scroll revealed backdrop on frame 1 before release");
	Expect.isTrue(host.sidebarVisible && gallery.isViewerBackdropRevealed(), "sidebar visible during trackpad scroll pull");
	Expect.isTrue(gallery.viewerPullOffset() > 0.0, "viewerPullOffset > 0 during scroll pull");
	Timer.sleepMillis(130);
	Expect.isTrue(gallery.onScroll(AppScrollEvent(0.0, 0.0, 384.0, 322.0, true, APP_SCROLL_ENDED, APP_SCROLL_NONE, noMods)), "scroll ended cancel");
	settleGalleryFrames(gallery, 40);
	Expect.intEq(host.revealFalseCalls, 2, "trackpad scroll cancel hid backdrop after settle");
	Expect.isFalse(host.sidebarVisible, "sidebar re-collapsed after trackpad scroll cancel");

	// 4. Two-finger touch drag-down reveals on frame 1 (before lift), hides after cancel settle.
	Vector<AppTouch> t0 = [
		AppTouch(11LL, APP_TOUCH_BEGAN, 0.4, 0.3, 40.0, 30.0),
		AppTouch(12LL, APP_TOUCH_BEGAN, 0.6, 0.3, 60.0, 30.0)
	];
	Vector<AppTouch> t1 = [
		AppTouch(11LL, APP_TOUCH_MOVED, 0.4, 0.36, 40.0, 36.0),
		AppTouch(12LL, APP_TOUCH_MOVED, 0.6, 0.36, 60.0, 36.0)
	];
	Vector<AppTouch> tEnd = [];
	Expect.isTrue(gallery.touches(AppTouchEvent(2.0, t0, 100.0, 100.0, noMods)), "touch pull began");
	Expect.isTrue(gallery.touches(AppTouchEvent(2.016, t1, 100.0, 100.0, noMods)), "touch pull frame 1");
	Expect.intEq(host.revealTrueCalls, 4, "touch drag revealed backdrop on frame 1 before lift");
	Expect.isTrue(host.sidebarVisible && gallery.isViewerBackdropRevealed(), "sidebar visible during touch pull");
	Expect.isTrue(gallery.viewerPullOffset() > 0.0, "viewerPullOffset > 0 during touch pull");
	Timer.sleepMillis(130);
	Expect.isTrue(gallery.touches(AppTouchEvent(2.15, tEnd, 100.0, 100.0, noMods)), "touch pull ended cancel");
	settleGalleryFrames(gallery, 40);
	Expect.intEq(host.revealFalseCalls, 3, "touch pull cancel hid backdrop after settle");
	Expect.isFalse(host.sidebarVisible, "sidebar re-collapsed after touch pull cancel");

	// 5. Pinch-out (onMagnify) reveals on frame 1 (before APP_GESTURE_ENDED), hides after cancel settle.
	Expect.isTrue(gallery.onMagnify(AppMagnifyEvent(0.0, 640.0, 389.0, APP_GESTURE_BEGAN, noMods)), "pinch-out began");
	Expect.isTrue(gallery.onMagnify(AppMagnifyEvent(Math.log(0.86), 640.0, 389.0, APP_GESTURE_CHANGED, noMods)), "pinch-out frame 1");
	Expect.intEq(host.revealTrueCalls, 5, "pinch-out revealed backdrop on frame 1 before release");
	Expect.isTrue(host.sidebarVisible && gallery.isViewerBackdropRevealed(), "sidebar visible during pinch-out");
	Expect.isTrue(gallery.onMagnify(AppMagnifyEvent(0.0, 384.0, 411.0, APP_GESTURE_ENDED, noMods)), "pinch-out ended cancel");
	settleGalleryFrames(gallery, 40);
	Expect.intEq(host.revealFalseCalls, 4, "pinch-out cancel hid backdrop after settle");
	Expect.isFalse(host.sidebarVisible, "sidebar re-collapsed after pinch-out cancel");
	expectNear(gallery.viewerZoom(), 1.0, 0.01, "viewerZoom reset to 1.0 after pinch-out cancel");

	gallery.close();
	window.close();
	GUI.close();
	print(f"PASS_BACKDROP_REVEAL_AND_MID_DRAG_SHIFT (revealTrue={host.revealTrueCalls}, revealFalse={host.revealFalseCalls}, dismiss={host.dismissStartCalls})\\n");
	return 0;
}
"""
    source.write_text(program, encoding="utf-8")
    plan = root / "Probe.link.json"
    compiled = native_compile(source, plan_path=plan)
    if not compiled.successful:
        raise AssertionError(f"compile failed: {compiled.failure} {compiled.diagnostics}")
    generated = root / "Probe.c"
    generated.write_text(compiled.c_source, encoding="utf-8")

    def runner(command, **kwargs):
        flags = ["-O2"] if Path(command[0]).name in {"clang", "clang++"} else []
        return subprocess.run([command[0], *flags, *command[1:]], env=apple_environment(), **kwargs)

    binary = root / "probe"
    NativePlanBuilder(runner=runner).build(
        plan_path=plan,
        generated_c=generated,
        output=binary,
        cc="/usr/bin/clang",
        cxx="/usr/bin/clang++",
    )
    res = subprocess.run(
        [str(binary)],
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
        env={**os.environ, "BTRC_GUI_BACKGROUND": "1"},
    )
    assert res.returncode == 0, (res.returncode, res.stdout, res.stderr)
    assert "PASS_BACKDROP_REVEAL_AND_MID_DRAG_SHIFT" in res.stdout, (res.stdout, res.stderr)
