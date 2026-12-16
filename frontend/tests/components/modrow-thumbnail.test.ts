/**
 * Component tests for the thumbnail of a mod row, driven through the view that
 * owns the rows.
 *
 * Setup: `ModsView` is mounted with catalog entries whose `thumbnail` field is
 * either a Forge URL or null, and the `get_thumbnails` RPC is answered, delayed
 * or rejected. Assertions read the image the row and the details dialog render,
 * the letter placeholder that stands in for it, and the payloads the RPC
 * received. Reason: the webview cannot load the Forge CDN URL itself, so a row
 * shows an image only if the backend handed it the bytes as a data URL — and the
 * request de-duplication that keeps a scrolling list down to a few RPC calls is
 * only visible across several mounted rows.
 *
 * Every test uses its own mod ids: the loader keeps one session cache per module
 * instance, and that instance is shared by the tests of this file.
 */

import { fireEvent, render, screen, waitFor, within } from '@testing-library/svelte';
import { tick } from 'svelte';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';

import type { CatalogEntry } from '$lib/api/client';
import { clearFilter } from '$lib/filterstate';
import { requestIntent, takeIntents } from '$lib/intents';
import { setSubNav } from '$lib/shellstate';
import { invalidate } from '$lib/viewcache';

import ModsView from '$lib/components/ModsView.svelte';
import { apiError } from '../support/errors';
import { catalogEntry, catalogMod, statusReport } from '../support/factories';
import { rpc } from '../support/rpc';

vi.mock('$lib/api/transport', async (importOriginal) => {
	const { transportMock } = await import('../support/rpc');
	return transportMock(await importOriginal<typeof import('$lib/api/transport')>());
});

const GAME_DIR = '/games/SPT';

/** A catalog entry whose mod carries a Forge thumbnail URL the webview cannot use. */
function entryWithThumbnail(id: number, name: string): CatalogEntry {
	return catalogEntry({
		mod: catalogMod({
			id,
			name,
			author: 'Ada',
			thumbnail: `https://cdn.sp-mod.com/thumbs/${id}.png`
		})
	});
}

/** The data URL the backend hands out for `modId`; distinct per id. */
function dataUrlOf(modId: number): string {
	return `data:image/png;base64,thumb-${modId}`;
}

/** Answers `get_thumbnails` for every requested id, the way the backend does. */
function serveThumbnails(): void {
	rpc.handle('get_thumbnails', (payload) => {
		const { mod_ids: modIds } = payload as { mod_ids: number[] };
		return {
			thumbnails: Object.fromEntries(modIds.map((modId) => [String(modId), dataUrlOf(modId)]))
		};
	});
}

function stubView(catalog: CatalogEntry[]): void {
	rpc.returns('browse_catalog', catalog);
	rpc.returns('status', statusReport());
	rpc.returns('list_mods', []);
	rpc.returns('list_favorites', { mod_ids: [] });
}

function mount(): { unmount: () => void } {
	const { unmount } = render(ModsView, {
		props: {
			path: GAME_DIR,
			refreshKey: 0,
			locked: false,
			sptVersion: '4.1.0',
			onbusy: () => undefined,
			onupdatable: () => undefined
		}
	});
	return { unmount };
}

/** The grid row of `name`, addressed through its own select checkbox. */
function rowOf(name: string): HTMLElement {
	const row = screen
		.getAllByRole('row')
		.find((candidate) => within(candidate).queryByLabelText(`Select ${name}`) !== null);
	if (row === undefined) {
		throw new Error(`no row for ${name}`);
	}
	return row;
}

/** The row's thumbnail image, or null while the row shows the letter instead. */
function thumbnailOf(name: string): HTMLImageElement | null {
	return rowOf(name).querySelector('img');
}

/** A run of catalog entries, all with an image, rendered in exactly this order. */
function manyEntries(firstId: number, count: number): CatalogEntry[] {
	return Array.from({ length: count }, (_unused, offset) =>
		entryWithThumbnail(firstId + offset, `Mod ${firstId + offset}`)
	);
}

/** The mod ids of every `get_thumbnails` batch so far, flattened into call order. */
function requestedIds(): number[] {
	return rpc
		.payloads('get_thumbnails')
		.flatMap((payload) => (payload as { mod_ids: number[] }).mod_ids);
}

/**
 * A stand-in for the browser's `IntersectionObserver`: happy-dom defines the
 * class but never delivers a callback, so revealing a row is only possible with
 * an observer the test drives itself.
 */
class FakeObserver {
	static readonly instances: FakeObserver[] = [];

	readonly targets: Element[] = [];

	constructor(
		private readonly callback: (entries: { isIntersecting: boolean }[]) => void,
		readonly options: { rootMargin: string }
	) {
		FakeObserver.instances.push(this);
	}

	observe(target: Element): void {
		this.targets.push(target);
	}

	disconnect(): void {
		this.targets.length = 0;
	}

	/** Reports the observed rows as visible, as the browser does when they scroll in. */
	reveal(): void {
		this.callback([{ isIntersecting: false }, { isIntersecting: true }]);
	}
}

/** The observer watching the row of `name`. */
function observerOf(name: string): FakeObserver {
	const observer = FakeObserver.instances.find((candidate) =>
		candidate.targets.includes(rowOf(name))
	);
	if (observer === undefined) {
		throw new Error(`no intersection observer watches the row of ${name}`);
	}
	return observer;
}

/** Waits until the row of `name` is on screen, so the loading effect has run. */
async function awaitRow(name: string): Promise<void> {
	await screen.findByLabelText(`Select ${name}`);
}

afterEach(() => {
	FakeObserver.instances.length = 0;
	rpc.reset();
	invalidate(GAME_DIR);
	clearFilter();
	setSubNav([], null);
	takeIntents(['reveal-mod']);
});

describe('what the row shows in place of the image', () => {
	it('never asks for image bytes when the mod has no thumbnail at all', async () => {
		stubView([catalogEntry({ mod: catalogMod({ id: 10, name: 'Nothing', thumbnail: null }) })]);
		mount();

		await awaitRow('Nothing');

		expect(rpc.payloads('get_thumbnails')).toEqual([]);
		expect(thumbnailOf('Nothing')).toBeNull();
		expect(within(rowOf('Nothing')).getByText('N')).toBeInTheDocument();
	});

	it('shows the initial letter while the image bytes are on their way and the image once they arrive', async () => {
		let deliver: (response: unknown) => void = () => undefined;
		rpc.handle(
			'get_thumbnails',
			() =>
				new Promise((resolve) => {
					deliver = resolve;
				})
		);
		stubView([entryWithThumbnail(20, 'Waiting')]);
		mount();

		await awaitRow('Waiting');
		await waitFor(() => {
			expect(rpc.payloads('get_thumbnails')).toEqual([{ mod_ids: [20] }]);
		});

		expect(thumbnailOf('Waiting')).toBeNull();
		expect(within(rowOf('Waiting')).getByText('W')).toBeInTheDocument();

		deliver({ thumbnails: { '20': dataUrlOf(20) } });

		await waitFor(() => {
			expect(thumbnailOf('Waiting')).toHaveAttribute('src', dataUrlOf(20));
		});
	});

	it('keeps the letter and opens no failure dialog when the image bytes cannot be fetched', async () => {
		rpc.rejects('get_thumbnails', apiError('The Forge is unreachable.', 'FORGE_DOWN'));
		stubView([entryWithThumbnail(50, 'Broken')]);
		mount();

		await awaitRow('Broken');
		await waitFor(() => {
			expect(rpc.payloads('get_thumbnails')).toEqual([{ mod_ids: [50] }]);
		});

		expect(thumbnailOf('Broken')).toBeNull();
		expect(within(rowOf('Broken')).getByText('B')).toBeInTheDocument();
		expect(screen.queryByRole('dialog')).toBeNull();
	});
});

describe('the loaded image', () => {
	it('puts the data URL the backend sent into the row image', async () => {
		serveThumbnails();
		stubView([entryWithThumbnail(30, 'Loaded')]);
		mount();

		await awaitRow('Loaded');

		await waitFor(() => {
			expect(thumbnailOf('Loaded')).toHaveAttribute('src', dataUrlOf(30));
		});
		expect(rpc.payloads('get_thumbnails')).toEqual([{ mod_ids: [30] }]);
	});

	it('shows the same image in the details dialog of the mod', async () => {
		const user = userEvent.setup();
		serveThumbnails();
		rpc.returns('get_mod_details', { mod: null, versions: [], description: 'A rifle pack.' });
		stubView([entryWithThumbnail(40, 'Detailed')]);
		mount();

		await user.click(await screen.findByRole('button', { name: 'Detailed' }));
		const dialog = await screen.findByRole('dialog', { name: 'Detailed' });

		await waitFor(() => {
			expect(dialog.querySelector('img')).toHaveAttribute('src', dataUrlOf(40));
		});
	});

	it('gives two rows that ask at the same time one RPC call and their own image each', async () => {
		serveThumbnails();
		stubView([entryWithThumbnail(60, 'First'), entryWithThumbnail(61, 'Second')]);
		mount();

		await awaitRow('Second');

		await waitFor(() => {
			expect(thumbnailOf('Second')).toHaveAttribute('src', dataUrlOf(61));
		});
		expect(thumbnailOf('First')).toHaveAttribute('src', dataUrlOf(60));
		expect(rpc.payloads('get_thumbnails')).toEqual([{ mod_ids: [60, 61] }]);
	});

	it('reuses the session cache when a row is left and mounted again, without a second call', async () => {
		serveThumbnails();
		stubView([entryWithThumbnail(70, 'Revisited')]);
		const first = mount();
		await awaitRow('Revisited');
		await waitFor(() => {
			expect(thumbnailOf('Revisited')).toHaveAttribute('src', dataUrlOf(70));
		});

		first.unmount();
		invalidate(GAME_DIR);
		mount();
		await awaitRow('Revisited');

		await waitFor(() => {
			expect(thumbnailOf('Revisited')).toHaveAttribute('src', dataUrlOf(70));
		});
		expect(rpc.payloads('get_thumbnails')).toEqual([{ mod_ids: [70] }]);
	});
});

/**
 * The row index decides whether a row loads its image right away. happy-dom
 * defines `IntersectionObserver` but never delivers a callback, so a gated row
 * stays unloaded here for the same reason an off-screen row does in the browser.
 */
describe('which rows fetch their image', () => {
	it('loads the first 60 rows at once and leaves the 61st to the intersection observer', async () => {
		serveThumbnails();
		const entries = manyEntries(200, 61);
		stubView(entries);
		mount();

		await screen.findByText('61 results');
		await waitFor(() => {
			expect(requestedIds()).toHaveLength(60);
		});

		expect(requestedIds()).toEqual(entries.slice(0, 60).map((entry) => entry.mod.id));
		expect(thumbnailOf('Mod 260')).toBeNull();
		expect(within(rowOf('Mod 260')).getByText('M')).toBeInTheDocument();
		await waitFor(() => {
			expect(thumbnailOf('Mod 259')).toHaveAttribute('src', dataUrlOf(259));
		});
	});

	it('loads every row at once where the browser has no intersection observer', async () => {
		vi.stubGlobal('IntersectionObserver', undefined);
		serveThumbnails();
		const entries = manyEntries(300, 61);
		stubView(entries);
		mount();

		await screen.findByText('61 results');
		await waitFor(() => {
			expect(requestedIds()).toHaveLength(61);
		});

		expect(requestedIds()).toEqual(entries.map((entry) => entry.mod.id));
		await waitFor(() => {
			expect(thumbnailOf('Mod 360')).toHaveAttribute('src', dataUrlOf(360));
		});
	});

	it('keeps the observers it has when a sort moves every row', async () => {
		vi.stubGlobal('IntersectionObserver', FakeObserver);
		serveThumbnails();
		const entries = manyEntries(2000, 120).map((entry, position) => ({
			...entry,
			mod: { ...entry.mod, downloads: position }
		}));
		stubView(entries);
		mount();

		await screen.findByText('120 results');
		const watching = FakeObserver.instances.length;
		expect(watching).toBe(60);

		await userEvent.click(screen.getByRole('button', { name: /Downloads/ }));
		await userEvent.click(screen.getByRole('button', { name: /Downloads/ }));

		expect(FakeObserver.instances).toHaveLength(watching);
	});

	it('fetches the image of a gated row as soon as the observer reports it visible', async () => {
		vi.stubGlobal('IntersectionObserver', FakeObserver);
		serveThumbnails();
		const entries = manyEntries(400, 61);
		stubView(entries);
		mount();

		await screen.findByText('61 results');
		await waitFor(() => {
			expect(requestedIds()).toHaveLength(60);
		});

		expect(FakeObserver.instances).toHaveLength(1);
		expect(observerOf('Mod 460').options.rootMargin).toBe('200px');
		expect(thumbnailOf('Mod 460')).toBeNull();

		observerOf('Mod 460').reveal();

		await waitFor(() => {
			expect(thumbnailOf('Mod 460')).toHaveAttribute('src', dataUrlOf(460));
		});
		expect(requestedIds().slice(60)).toEqual([460]);
	});
});

/** The animation frames of a test: `run` plays one, `runAll` plays them until none is requested. */
interface ManualFrames {
	run: () => Promise<void>;
	runAll: () => Promise<void>;
}

/** More frames than growing any list of this file takes, so growth that never ends fails the test. */
const FRAME_LIMIT = 100;

/**
 * Animation frames the test runs itself, so the table's growth from the rows in
 * view to the whole list advances only when the test says so, however slow the
 * machine is. A cancelled frame never runs, as in the browser.
 */
function manualFrames(): ManualFrames {
	const queue = new Map<number, FrameRequestCallback>();
	let lastHandle = 0;
	vi.stubGlobal('requestAnimationFrame', (callback: FrameRequestCallback) => {
		lastHandle += 1;
		queue.set(lastHandle, callback);
		return lastHandle;
	});
	vi.stubGlobal('cancelAnimationFrame', (handle: number) => {
		queue.delete(handle);
	});
	async function run(): Promise<void> {
		for (const handle of [...queue.keys()]) {
			const callback = queue.get(handle);
			queue.delete(handle);
			callback?.(0);
		}
		await tick();
	}
	async function runAll(): Promise<void> {
		for (let count = 0; queue.size > 0; count += 1) {
			if (count === FRAME_LIMIT) {
				throw new Error(`still requesting frames after ${FRAME_LIMIT} of them`);
			}
			await run();
		}
	}
	return { run, runAll };
}

/** The rows currently in the DOM. */
function renderedRows(): NodeListOf<Element> {
	return document.querySelectorAll('[id^="modrow-"]');
}

/** Gives each entry a download count matching its position, so a sort by downloads reorders them. */
function downloadsInOrder(entries: CatalogEntry[]): CatalogEntry[] {
	return entries.map((entry, position) => ({
		...entry,
		mod: { ...entry.mod, downloads: position }
	}));
}

/**
 * Gives every element a 440px viewport and 44px rows, a scroll position that
 * sticks, and a position on screen that moves as the page scrolls -- happy-dom
 * lays nothing out, forgets a scrollTop as soon as it is set and reports every
 * element at the top of the screen. Returns a way to scroll as a user would.
 */
function fakeLayout(): { scrollTo: (top: number) => void } {
	let scrolled = 0;
	vi.spyOn(HTMLElement.prototype, 'clientHeight', 'get').mockReturnValue(440);
	vi.spyOn(HTMLElement.prototype, 'offsetHeight', 'get').mockReturnValue(44);
	vi.spyOn(Element.prototype, 'getBoundingClientRect').mockImplementation(
		() => new DOMRect(0, -scrolled, 0, 0)
	);
	vi.spyOn(Element.prototype, 'scrollTop', 'get').mockImplementation(() => scrolled);
	vi.spyOn(Element.prototype, 'scrollTop', 'set').mockImplementation((top: number) => {
		scrolled = top;
	});
	return {
		scrollTo: (top: number) => {
			scrolled = top;
			window.dispatchEvent(new Event('scroll'));
		}
	};
}

/**
 * happy-dom lays nothing out, so the table renders every row there. Giving the
 * document a viewport and the rows a height is what a real window has, and
 * then only the rows in view and the overscan around them may be rendered. A list
 * that grows to its end has 120 rows: 20 in view, then two frames of 50 more.
 */
describe('which rows are rendered', () => {
	afterEach(() => {
		vi.restoreAllMocks();
	});

	it('ends with every row rendered, so scrolling mounts nothing', async () => {
		const frames = manualFrames();
		const layout = fakeLayout();
		serveThumbnails();
		stubView(manyEntries(3000, 120));
		mount();
		await screen.findByText('120 results');
		await tick();
		expect(renderedRows()).toHaveLength(20);

		await frames.runAll();

		const grown = [...renderedRows()];
		expect(grown).toHaveLength(120);

		layout.scrollTo(80 * 44);
		await frames.runAll();

		const scrolled = [...renderedRows()];
		expect(scrolled).toHaveLength(120);
		expect(scrolled.every((row, position) => row === grown[position])).toBe(true);
	});

	it('renders the rows at a new scroll position at once while the list is still growing', async () => {
		const frames = manualFrames();
		const layout = fakeLayout();
		serveThumbnails();
		stubView(manyEntries(6000, 400));
		mount();
		await screen.findByText('400 results');
		await tick();
		expect(renderedRows()).toHaveLength(20);

		layout.scrollTo(100 * 44);
		await frames.run();

		expect(document.getElementById('modrow-6100')).not.toBeNull();
		expect(renderedRows().length).toBeLessThan(400);
	});

	it('starts again from the rows in view when a sort changes the list', async () => {
		const frames = manualFrames();
		fakeLayout();
		serveThumbnails();
		stubView(downloadsInOrder(manyEntries(3500, 120)));
		mount();
		await screen.findByText('120 results');
		await tick();
		// Looked up while few rows are mounted: a query by role walks every one of them.
		const sortByDownloads = screen.getByRole('button', { name: /Downloads/ });
		await frames.runAll();
		expect(renderedRows()).toHaveLength(120);

		await fireEvent.click(sortByDownloads);
		await tick();
		expect(renderedRows()).toHaveLength(20);

		await frames.runAll();
		expect(renderedRows()).toHaveLength(120);
	});

	it('grows at the same pace after a sort interrupts the growth of the previous order', async () => {
		const frames = manualFrames();
		fakeLayout();
		serveThumbnails();
		stubView(downloadsInOrder(manyEntries(7000, 120)));
		mount();
		await screen.findByText('120 results');
		await tick();
		await frames.run();
		expect(renderedRows()).toHaveLength(70);

		await fireEvent.click(screen.getByRole('button', { name: /Downloads/ }));
		await tick();
		expect(renderedRows()).toHaveLength(20);

		await frames.run();
		expect(renderedRows()).toHaveLength(70);
	});

	it('scrolls a revealed mod outside the rendered rows into them and focuses it', async () => {
		manualFrames();
		fakeLayout();
		serveThumbnails();
		stubView(manyEntries(4000, 400));
		mount();
		await screen.findByText('400 results');
		await tick();
		expect(document.getElementById('modrow-4300')).toBeNull();

		requestIntent({ kind: 'reveal-mod', modId: 4300 });

		await waitFor(() => {
			expect(document.activeElement?.id).toBe('modrow-4300');
		});
	});

	it('hands the tab stop to a rendered row when a sort moves the focused row out of view', async () => {
		manualFrames();
		fakeLayout();
		serveThumbnails();
		stubView(downloadsInOrder(manyEntries(5000, 400)));
		mount();
		await screen.findByText('400 results');
		await tick();
		document.getElementById('modrow-5000')?.focus();
		await waitFor(() => {
			expect(document.activeElement?.id).toBe('modrow-5000');
		});

		await fireEvent.click(screen.getByRole('button', { name: /Downloads/ }));
		await tick();

		expect(document.getElementById('modrow-5000')).toBeNull();
		expect(document.querySelectorAll('[id^="modrow-"][tabindex="0"]')).toHaveLength(1);
	});
});
