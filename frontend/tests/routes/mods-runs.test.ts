/**
 * Component tests for mod runs that outlive the folder or the page they started in.
 *
 * Setup: the mods page is mounted beside the real title bar and command palette,
 * with two synthetic game folders whose catalogs differ and follow the operations
 * that succeeded. A gate holds the mod operations, so a test can act while a run
 * is still going. Assertions read the
 * operations that reached the backend, with the folder each one carried, and the
 * state of the buttons. Reason: a run that follows a folder switch changes the
 * wrong installation, and a second run beside the first one is only visible where
 * buttons, the palette and the title bar meet the mounted page.
 *
 * Isolation: the page and its modules keep state between the tests of this file,
 * so every test uses folders of its own and ends with all runs finished.
 */

import { cleanup, render, screen, waitFor, within } from '@testing-library/svelte';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import type {
	CatalogEntry,
	LaunchStatus,
	ModInfo,
	StatusReport,
	SyncCatalogResponse
} from '$lib/api/client';
import { clearFilter } from '$lib/filterstate';
import { requestIntent, takeIntents } from '$lib/intents';
import { setGameDir, setSubNav } from '$lib/shellstate';
import { invalidate } from '$lib/viewcache';

import CommandPalette from '$lib/components/CommandPalette.svelte';
import TopBar from '$lib/components/TopBar.svelte';
import Page from '../../src/routes/+page.svelte';
import { apiError } from '../support/errors';
import { catalogEntry, catalogMod, catalogVersion, launchStatus, modInfo } from '../support/factories';
import { setPageUrl } from '../support/pagestate';
import { rpc } from '../support/rpc';

vi.mock('$lib/api/transport', async (importOriginal) => {
	const { transportMock } = await import('../support/rpc');
	return transportMock(await importOriginal<typeof import('$lib/api/transport')>());
});

vi.mock('$app/navigation', () => ({ goto: vi.fn(() => Promise.resolve()) }));

vi.mock('$app/state', async () => {
	const { pageMock } = await import('../support/pagestate');
	return pageMock;
});

vi.mock('@tauri-apps/plugin-dialog', () => ({ open: vi.fn(), save: vi.fn() }));
vi.mock('@tauri-apps/plugin-opener', () => ({ openUrl: vi.fn() }));
vi.mock('@tauri-apps/api/window', () => ({ getCurrentWindow: vi.fn() }));

type User = ReturnType<typeof userEvent.setup>;
type Outcome = 'succeeds' | 'fails';

const OUTCOMES: Outcome[] = ['succeeds', 'fails'];

const statusReport: StatusReport = {
	spt_version: '4.1.0',
	modified_profiles: [],
	modified_configs: [],
	modified_mod_settings: [],
	manual_mods: [],
	game_files_changed: [],
	other_modified: [],
	other_untracked: []
};

const syncResponse: SyncCatalogResponse = {
	new_mods: 0,
	updated_mods: 0,
	new_versions: 0,
	updated_versions: 0,
	pages: 1,
	full: false,
	operation_id: 'op'
};

function current(id: number, name: string): CatalogEntry {
	return catalogEntry({
		mod: catalogMod({ id, name }),
		state: 'installed',
		installed_version: '1.0.0'
	});
}

function outdated(id: number, name: string): CatalogEntry {
	return catalogEntry({
		mod: catalogMod({ id, name }),
		state: 'update_available',
		installed_version: '1.0.0',
		latest_version: catalogVersion({ version: '2.0.0' })
	});
}

const OLD_CATALOG = [current(2, 'Beta'), outdated(3, 'Gamma'), outdated(4, 'Delta')];
const NEW_CATALOG = [outdated(5, 'Epsilon')];

let folderCount = 0;
let oldDir = '';
let newDir = '';

/** What succeeded so far, each as `<folder> <mod>`. */
const updated = new Set<string>();
const disabled = new Set<string>();

/** The catalog of the folder, after the operations that succeeded in it. */
function catalogOf(payload: unknown): CatalogEntry[] {
	const path = pathOf(payload);
	return (path === oldDir ? OLD_CATALOG : NEW_CATALOG).map((entry) => {
		const key = `${path} ${entry.mod.name.toLowerCase()}`;
		if (disabled.has(key)) {
			return { ...entry, state: 'available', installed_version: null };
		}
		return updated.has(key) ? { ...entry, state: 'installed', installed_version: '2.0.0' } : entry;
	});
}

/** The installed mods of the folder, each named by its lowercased Forge name. */
function installedIn(payload: unknown): ModInfo[] {
	return catalogOf(payload).map((entry) => {
		const name = entry.mod.name.toLowerCase();
		return modInfo({
			name,
			forge_id: String(entry.mod.id),
			state: disabled.has(`${pathOf(payload)} ${name}`) ? 'disabled' : 'installed'
		});
	});
}

interface Gate {
	opened: Promise<void>;
	open: () => void;
}

function createGate(): Gate {
	let open: () => void = () => undefined;
	const opened = new Promise<void>((resolve) => {
		open = resolve;
	});
	return { opened, open };
}

let gate: Gate = createGate();

/** Lets every call to `name` wait for the gate and then end with `outcome`. */
function hold(name: string, outcome: Outcome, answer: (payload: unknown) => unknown): void {
	rpc.handle(name, async (payload) => {
		await gate.opened;
		if (outcome === 'fails') {
			throw apiError('The disk is full.', 'DISK_FULL');
		}
		return answer(payload);
	});
}

function pathOf(payload: unknown): string {
	return (payload as { path: string }).path;
}

/** Every mod operation that reached the backend, as `<operation> <folder> <mod>`. */
function operations(): string[] {
	return ['update_mod', 'disable_mod'].flatMap((name) =>
		rpc.payloads(name).map((payload) => {
			const { path, name: mod } = payload as { path: string; name: string };
			return `${name} ${path} ${mod}`;
		})
	);
}

/** Gives everything that is able to go on the time to do so. */
async function settle(): Promise<void> {
	for (let turn = 0; turn < 20; turn += 1) {
		await new Promise((resolve) => setTimeout(resolve, 0));
	}
}

function updateAllButton(): HTMLElement {
	return screen.getByRole('button', { name: /^(Updating…|Update all \(\d+\))$/ });
}

function rowOf(name: string): HTMLElement {
	const row = screen.getByRole('checkbox', { name: `Select ${name}` }).closest('[role="row"]');
	if (!(row instanceof HTMLElement)) {
		throw new Error(`no row for ${name}`);
	}
	return row;
}

/** Mounts the page and waits until its rows are there and it is idle again. */
async function mountIdlePage(): Promise<() => void> {
	const { unmount } = render(Page);
	await screen.findByLabelText('Select Gamma');
	await waitFor(() => {
		expect(updateAllButton()).toBeEnabled();
	});
	await settle();
	return unmount;
}

async function runCommand(user: User, title: string): Promise<void> {
	// A button that was just disabled keeps the focus and swallows the shortcut.
	await user.click(screen.getByText('sptmod'));
	await user.keyboard('{Control>}k{/Control}');
	const palette = await screen.findByRole('dialog', { name: 'Commands' });
	await user.keyboard(title);
	expect(within(palette).getByRole('option', { selected: true })).toHaveTextContent(title);
	await user.keyboard('{Enter}');
	await settle();
}

/** Goes from the old folder to the new one, or back. */
async function switchFolder(user: User, back = false): Promise<void> {
	await user.click(screen.getByTitle(back ? newDir : oldDir));
	await user.click(screen.getByRole('button', { name: 'Change folder' }));
	await enterFolder(user, back ? oldDir : newDir);
	await screen.findByLabelText(back ? 'Select Gamma' : 'Select Epsilon');
	await settle();
}

async function enterFolder(user: User, folder: string): Promise<void> {
	const input = await screen.findByLabelText('SPT installation folder');
	await user.clear(input);
	await user.type(input, folder);
	await user.click(screen.getByRole('button', { name: 'Continue' }));
	await settle();
}

interface Run {
	id: string;
	start: (user: User) => Promise<void>;
	/** The operation and the mods the whole run consists of. */
	operation: string;
	mods: string[];
	/** The mods with an update left, and the state of Gamma, once the run succeeded. */
	left: string[];
	gamma: string;
}

const RUNS: Run[] = [
	{
		id: 'an "Update all" run',
		start: (user) => user.click(updateAllButton()),
		operation: 'update_mod',
		mods: ['gamma', 'delta'],
		left: [],
		gamma: 'Active'
	},
	{
		id: 'a bulk run',
		start: async (user) => {
			await user.click(screen.getByRole('checkbox', { name: 'Select Beta' }));
			await user.click(screen.getByRole('checkbox', { name: 'Select Gamma' }));
			await user.click(await screen.findByRole('button', { name: 'Disable (2)' }));
		},
		operation: 'disable_mod',
		mods: ['beta', 'gamma'],
		left: ['delta'],
		gamma: 'Disabled'
	},
	{
		id: 'a row operation',
		start: (user) => user.click(within(rowOf('Gamma')).getByRole('button', { name: 'Disable' })),
		operation: 'disable_mod',
		mods: ['gamma'],
		left: ['delta'],
		gamma: 'Disabled'
	}
];

function operationsOf(run: Run): string[] {
	return run.mods.map((mod) => `${run.operation} ${oldDir} ${mod}`);
}

const RUN_OUTCOMES = RUNS.flatMap((run) =>
	OUTCOMES.map((outcome) => ({ id: run.id, run, outcome }))
);

function holdOperations(outcome: Outcome): void {
	const keyOf = (payload: unknown): string =>
		`${pathOf(payload)} ${(payload as { name: string }).name}`;
	hold('update_mod', outcome, (payload) => {
		updated.add(keyOf(payload));
		return { name: 'mod', version: '2.0.0', commit: 'c0ffee', warnings: [] };
	});
	hold('disable_mod', outcome, (payload) => {
		disabled.add(keyOf(payload));
		return { name: 'mod', state: 'disabled' };
	});
}

/**
 * Checks that the page shows what `run` left behind, and that mods can be
 * changed again: first every update still offered, then a single row.
 */
async function expectFollowed(user: User, run: Run, outcome: Outcome): Promise<void> {
	const left = outcome === 'succeeds' ? run.left : ['gamma', 'delta'];
	await waitFor(() => {
		expect(updateAllButton()).toHaveTextContent(`Update all (${left.length})`);
		expect((updateAllButton() as HTMLButtonElement).disabled).toBe(left.length === 0);
		expect(
			within(rowOf('Gamma')).getByText(outcome === 'succeeds' ? run.gamma : 'Update available')
		).toBeInTheDocument();
	});
	expect(operations()).toEqual(operationsOf(run));

	const updates = rpc.payloads('update_mod').length;
	await user.click(updateAllButton());
	await settle();
	expect(rpc.payloads('update_mod').slice(updates)).toEqual(
		left.map((name): unknown => expect.objectContaining({ path: oldDir, name }))
	);

	const menuEntry = within(rowOf('Delta')).getAllByRole('button', { name: 'Disable' }).at(-1);
	await user.click(menuEntry as HTMLElement);
	await settle();
	expect(rpc.payloads('disable_mod').at(-1)).toEqual({ path: oldDir, name: 'delta' });
}

/** Starts `run` and waits until its first operation is held at the gate. */
async function startHeld(user: User, run: Run): Promise<void> {
	await run.start(user);
	await waitFor(() => {
		expect(operations()).toEqual(operationsOf(run).slice(0, 1));
	});
}

beforeEach(() => {
	folderCount += 1;
	oldDir = `/games/old-${folderCount}`;
	newDir = `/games/new-${folderCount}`;
	gate = createGate();
	setPageUrl('http://localhost/');
	localStorage.setItem('sptmod.game_dir', oldDir);
	updated.clear();
	disabled.clear();
	rpc.returns('status', statusReport);
	rpc.returns('launch_status', launchStatus());
	rpc.returns('sync_catalog', syncResponse);
	rpc.returns('list_profiles', []);
	rpc.returns('list_favorites', { mod_ids: [] });
	rpc.handle('browse_catalog', catalogOf);
	rpc.handle('list_mods', installedIn);
	rpc.handle('init_game_dir', (payload) => ({
		game_dir: pathOf(payload),
		commit: 'c0ffee',
		spt_version: '4.1.0',
		warnings: [],
		not_adopted: [],
		pre_existing_mods: [],
		adopted: []
	}));
	const noop = (): void => undefined;
	render(TopBar, {
		props: { theme: 'dark', maximized: false, onToggleTheme: noop, onToggleMaximize: noop }
	});
	render(CommandPalette, { props: { pathname: '/', theme: 'dark', onToggleTheme: noop } });
});

afterEach(async () => {
	gate.open();
	await settle();
	cleanup();
	rpc.reset();
	invalidate(oldDir);
	invalidate(newDir);
	clearFilter();
	setSubNav([], null);
	setGameDir(null);
	takeIntents(['snapshot', 'launch', 'sync', 'update-all', 'change-folder', 'reveal-mod']);
});

describe('changing the folder while a run is going', () => {
	it.each(RUNS)('keeps every operation of $id in the folder it started in', async (run) => {
		const user = userEvent.setup();
		holdOperations('succeeds');
		await mountIdlePage();
		await startHeld(user, run);

		await switchFolder(user);
		gate.open();
		await settle();

		expect(operations()).toEqual(operationsOf(run));
	});

	it.each(RUNS)('starts no update in the new folder before $id has ended', async (run) => {
		const user = userEvent.setup();
		holdOperations('succeeds');
		await mountIdlePage();
		await startHeld(user, run);
		await switchFolder(user);

		expect(updateAllButton()).toBeDisabled();
		await runCommand(user, 'Update all');
		expect(operations()).toEqual(operationsOf(run).slice(0, 1));

		gate.open();
		await waitFor(() => {
			expect(updateAllButton()).toBeEnabled();
		});
		await user.click(updateAllButton());
		await waitFor(() => {
			expect(operations()).toContain(`update_mod ${newDir} epsilon`);
		});
	});

	it.each(OUTCOMES)(
		'leaves the update targets of the new folder alone when the old run %s',
		async (outcome) => {
			const user = userEvent.setup();
			holdOperations(outcome);
			await mountIdlePage();
			await startHeld(user, RUNS[0]);
			await switchFolder(user);
			// A reload would repair overwritten targets, so none may get through from here on.
			rpc.handle('browse_catalog', () => new Promise(() => undefined));

			gate.open();
			await settle();

			expect(updateAllButton()).toHaveTextContent('Update all (1)');
			expect(updateAllButton()).toBeEnabled();
		}
	);
});

describe('requesting "Update all" while a run is going', () => {
	it.each(RUN_OUTCOMES)(
		'starts nothing beside $id and works again once it $outcome',
		async ({ run, outcome }) => {
			const user = userEvent.setup();
			holdOperations(outcome);
			await mountIdlePage();
			await startHeld(user, run);

			expect(updateAllButton()).toBeDisabled();
			await runCommand(user, 'Update all');
			expect(operations()).toEqual(operationsOf(run).slice(0, 1));

			gate.open();
			await expectFollowed(user, run, outcome);
		}
	);

	it.each(RUN_OUTCOMES)(
		'starts nothing on a page opened anew beside $id and works again once it $outcome',
		async ({ run, outcome }) => {
			const user = userEvent.setup();
			holdOperations(outcome);
			const leave = await mountIdlePage();
			await startHeld(user, run);

			leave();
			requestIntent({ kind: 'update-all' });
			render(Page);
			await screen.findByLabelText('Select Gamma');
			await settle();
			expect(operations()).toEqual(operationsOf(run).slice(0, 1));
			expect(updateAllButton()).toBeDisabled();
			expect(within(rowOf('Gamma')).getByRole('button', { name: 'Update' })).toBeDisabled();

			await runCommand(user, 'Update all');
			expect(operations()).toEqual(operationsOf(run).slice(0, 1));

			gate.open();
			await expectFollowed(user, run, outcome);
		}
	);
});

describe('changing mods while an "Update all" run is going', () => {
	it('starts no bulk run on the rows that were already selected', async () => {
		const user = userEvent.setup();
		holdOperations('succeeds');
		await mountIdlePage();
		await user.click(screen.getByRole('checkbox', { name: 'Select Beta' }));
		const disable = await screen.findByRole('button', { name: 'Disable (1)' });
		await startHeld(user, RUNS[0]);

		await user.click(disable);
		await settle();
		expect(rpc.payloads('disable_mod')).toEqual([]);

		gate.open();
		await settle();
		await user.click(await screen.findByRole('button', { name: 'Disable (1)' }));
		await waitFor(() => {
			expect(rpc.payloads('disable_mod')).toEqual([{ path: oldDir, name: 'beta' }]);
		});
	});

	it('starts no row operation from a confirmation that was already open', async () => {
		const user = userEvent.setup();
		holdOperations('succeeds');
		await mountIdlePage();
		await user.click(within(rowOf('Beta')).getAllByRole('button', { name: 'Disable' })[0]);
		const dialog = await screen.findByRole('dialog', { name: 'Disable Beta?' });
		const confirm = within(dialog).getByRole('button', { name: 'Disable' });
		await runCommand(user, 'Update all');
		expect(operations()).toEqual([`update_mod ${oldDir} gamma`]);

		await user.click(confirm);
		await settle();

		expect(rpc.payloads('disable_mod')).toEqual([]);
	});
});

describe('requesting a catalog sync while one is going', () => {
	const SOURCES: { id: string; request: (user: User) => Promise<void> }[] = [
		{
			id: 'the title bar',
			request: (user) =>
				user.click(
					within(screen.getByRole('banner')).getByRole('button', { name: 'Sync catalog' })
				)
		},
		{ id: 'the command palette', request: (user) => runCommand(user, 'Sync catalog') }
	];

	function syncButton(): HTMLElement {
		const header = updateAllButton().parentElement;
		if (header === null) {
			throw new Error('the page header is not rendered');
		}
		return within(header).getByRole('button', { name: /^(Syncing…|Sync catalog)$/ });
	}

	const CASES = SOURCES.flatMap((source) => OUTCOMES.map((outcome) => ({ ...source, outcome })));

	it.each(CASES)(
		'starts no second sync from $id and works again once the first one $outcome',
		async ({ request, outcome }) => {
			const user = userEvent.setup();
			await mountIdlePage();
			hold('sync_catalog', outcome, () => syncResponse);
			const before = rpc.payloads('sync_catalog').length;
			await user.click(syncButton());
			await settle();

			await request(user);
			await settle();
			expect(rpc.payloads('sync_catalog')).toHaveLength(before + 1);

			gate.open();
			await settle();
			await request(user);
			await settle();
			expect(rpc.payloads('sync_catalog')).toHaveLength(before + 2);
		}
	);

	it.each(CASES)(
		'starts no second sync from $id on a page opened anew until the first one $outcome',
		async ({ request, outcome }) => {
			const user = userEvent.setup();
			const leave = await mountIdlePage();
			hold('sync_catalog', outcome, () => syncResponse);
			const before = rpc.payloads('sync_catalog').length;
			await user.click(syncButton());
			await settle();

			leave();
			render(Page);
			await screen.findByLabelText('Select Gamma');
			await settle();
			await request(user);
			await settle();
			expect(rpc.payloads('sync_catalog')).toHaveLength(before + 1);
			expect(syncButton()).toBeDisabled();

			gate.open();
			await waitFor(() => {
				expect(syncButton()).toBeEnabled();
			});
			await request(user);
			await settle();
			expect(rpc.payloads('sync_catalog')).toHaveLength(before + 2);
		}
	);
});

describe('the automatic sync of a folder', () => {
	it('is made up on the next visit when the sync of another folder was in the way', async () => {
		const user = userEvent.setup();
		hold('sync_catalog', 'succeeds', () => syncResponse);
		const syncedFolders = (): string[] => rpc.payloads('sync_catalog').map(pathOf);
		const { unmount: leave } = render(Page);
		await screen.findByLabelText('Select Gamma');
		await switchFolder(user);
		expect(syncedFolders()).toEqual([oldDir]);
		gate.open();
		await settle();

		leave();
		const { unmount: leaveAgain } = render(Page);
		await screen.findByLabelText('Select Epsilon');
		await settle();
		expect(syncedFolders()).toEqual([oldDir, newDir]);

		leaveAgain();
		render(Page);
		await screen.findByLabelText('Select Epsilon');
		await settle();
		expect(syncedFolders()).toEqual([oldDir, newDir]);
	});
});

describe('the note about a finished operation', () => {
	it.each([
		{ outcome: 'succeeds' as const, note: /Updated 2 mods/ },
		{ outcome: 'fails' as const, note: /2 failed/ }
	])(
		'stays out of the new folder when the "Update all" run of the old one $outcome there',
		async ({ outcome, note }) => {
			const user = userEvent.setup();
			holdOperations(outcome);
			await mountIdlePage();
			await startHeld(user, RUNS[0]);
			await switchFolder(user);

			gate.open();
			await settle();

			expect(operations()).toHaveLength(2);
			expect(screen.queryByText(note)).toBeNull();
		}
	);

	it.each([
		{ outcome: 'succeeds' as const, note: /7 new/ },
		{ outcome: 'fails' as const, note: /The disk is full/ }
	])(
		'stays out of the new folder when the sync of the old one $outcome there',
		async ({ outcome, note }) => {
			const user = userEvent.setup();
			await mountIdlePage();
			hold('sync_catalog', outcome, () => ({ ...syncResponse, new_mods: 7 }));
			await runCommand(user, 'Sync catalog');
			// Only the old folder's sync may say anything, whether or not the new one syncs too.
			rpc.returns('sync_catalog', syncResponse);
			await switchFolder(user);

			gate.open();
			await settle();

			expect(screen.queryByText(note)).toBeNull();
		}
	);

	it('is gone when the player goes back to a folder that was synced before', async () => {
		const user = userEvent.setup();
		holdOperations('succeeds');
		gate.open();
		await mountIdlePage();
		await switchFolder(user);
		await user.click(updateAllButton());
		expect(await screen.findByText('Updated 1 mod.')).toBeInTheDocument();

		await switchFolder(user, true);

		expect(screen.queryByText('Updated 1 mod.')).toBeNull();
	});
});

describe('a catalog answer of the old folder that arrives after the switch', () => {
	/** Opens the new folder while the catalog of the old one is still on its way. */
	async function switchWhileLoading(user: User, newCatalog: Promise<void>): Promise<void> {
		rpc.handle('browse_catalog', async (payload) => {
			await (pathOf(payload) === oldDir ? gate.opened : newCatalog);
			return catalogOf(payload);
		});
		rpc.returns('update_mod', { name: 'mod', version: '2.0.0', commit: 'c0ffee', warnings: [] });
		render(Page);
		await screen.findByRole('heading', { name: 'Mods' });
		await settle();
		await user.click(screen.getByTitle(oldDir));
		await user.click(screen.getByRole('button', { name: 'Change folder' }));
		await enterFolder(user, newDir);
	}

	it('leaves the update targets of the loaded new folder alone', async () => {
		const user = userEvent.setup();
		await switchWhileLoading(user, Promise.resolve());
		await screen.findByLabelText('Select Epsilon');

		gate.open();
		await settle();

		expect(updateAllButton()).toHaveTextContent('Update all (1)');
		await user.click(updateAllButton());
		await settle();
		expect(operations()).toEqual([`update_mod ${newDir} epsilon`]);
	});

	it('gives the new folder no update targets while that one is still loading', async () => {
		const user = userEvent.setup();
		const newCatalog = createGate();
		await switchWhileLoading(user, newCatalog.opened);

		gate.open();
		await settle();

		expect(updateAllButton()).toHaveTextContent('Update all (0)');
		// The request waits for the new folder to name its updates, and takes only those.
		await runCommand(user, 'Update all');
		expect(operations()).toEqual([]);
		newCatalog.open();
		await waitFor(() => {
			expect(operations()).toEqual([`update_mod ${newDir} epsilon`]);
		});
	});
});

describe('a run that ends while another page is open', () => {
	it('is not repeated by a waiting "Update all" request', async () => {
		const user = userEvent.setup();
		holdOperations('succeeds');
		const leave = await mountIdlePage();
		await startHeld(user, RUNS[0]);
		leave();
		gate.open();
		await settle();
		const finished = operations();

		requestIntent({ kind: 'update-all' });
		render(Page);
		await screen.findByLabelText('Select Gamma');
		await settle();

		expect(finished).toHaveLength(2);
		expect(operations()).toEqual(finished);
		expect(updateAllButton()).toHaveTextContent('Update all (0)');
	});
});

describe('a page opened anew while a catalog sync is going', () => {
	it('shows what the sync brought in once it has ended', async () => {
		const user = userEvent.setup();
		const leave = await mountIdlePage();
		let synced = false;
		hold('sync_catalog', 'succeeds', () => {
			synced = true;
			return { ...syncResponse, updated_mods: 1 };
		});
		rpc.handle('browse_catalog', (payload) =>
			synced ? [outdated(2, 'Beta'), ...OLD_CATALOG.slice(1)] : catalogOf(payload)
		);
		await runCommand(user, 'Sync catalog');
		leave();
		render(Page);
		await screen.findByLabelText('Select Beta');
		await settle();
		expect(within(rowOf('Beta')).getByText('Active')).toBeInTheDocument();

		gate.open();

		await waitFor(() => {
			expect(updateAllButton()).toHaveTextContent('Update all (3)');
			expect(within(rowOf('Beta')).getByText('Update available')).toBeInTheDocument();
		});
	});
});

describe('the selection bar while a row operation is going', () => {
	it.each(OUTCOMES)('offers no bulk run until the operation %s', async (outcome) => {
		const user = userEvent.setup();
		holdOperations(outcome);
		await mountIdlePage();
		await user.click(screen.getByRole('checkbox', { name: 'Select Beta' }));
		await user.click(screen.getByRole('checkbox', { name: 'Select Delta' }));
		const bulkButtons = (): HTMLElement[] =>
			['Disable (2)', 'Update selected (1)'].map((name) => screen.getByRole('button', { name }));
		for (const button of bulkButtons()) {
			expect(button).toBeEnabled();
		}

		await startHeld(user, RUNS[2]);
		for (const button of bulkButtons()) {
			expect(button).toBeDisabled();
		}

		gate.open();
		await settle();
		for (const button of bulkButtons()) {
			expect(button).toBeEnabled();
		}
	});
});

describe('asking for the game status', () => {
	const gameRuns = launchStatus({ client_running: true });
	const paused = /mod changes are paused/;
	/** Longer than any pause between two requests, and shorter than three of the longest. */
	const WINDOW_MS = 25_000;

	let user: User;

	beforeEach(() => {
		vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'], shouldAdvanceTime: true });
		user = userEvent.setup({ advanceTimers: (ms) => vi.advanceTimersByTimeAsync(ms) });
	});

	afterEach(() => {
		vi.useRealTimers();
	});

	/** Keeps the first request open until the returned function answers it. */
	function holdFirstStatus(): (value: LaunchStatus) => void {
		let answer: (value: LaunchStatus) => void = () => undefined;
		const first = new Promise<LaunchStatus>((resolve) => {
			answer = resolve;
		});
		rpc.handle('launch_status', () =>
			rpc.payloads('launch_status').length === 1 ? first : launchStatus()
		);
		return answer;
	}

	/** How many requests there were for that folder so far. */
	function requests(folder: string): number {
		return rpc.payloads('launch_status').filter((payload) => pathOf(payload) === folder).length;
	}

	async function openSetup(): Promise<void> {
		await user.click(screen.getByTitle(oldDir));
		await user.click(screen.getByRole('button', { name: 'Change folder' }));
		await screen.findByLabelText('SPT installation folder');
	}

	it('ends when the page is left between two requests', async () => {
		const leave = await mountIdlePage();
		const before = requests(oldDir);
		expect(before).toBeGreaterThan(0);

		leave();
		await vi.advanceTimersByTimeAsync(WINDOW_MS);

		expect(requests(oldDir)).toBe(before);
	});

	it('ends when the page is left before a request was answered', async () => {
		const answer = holdFirstStatus();
		const leave = await mountIdlePage();

		leave();
		answer(gameRuns);
		await vi.advanceTimersByTimeAsync(WINDOW_MS);

		expect(requests(oldDir)).toBe(1);
	});

	it('does not begin when the page is left before the folder was checked', async () => {
		rpc.handle('status', async () => {
			await gate.opened;
			return statusReport;
		});
		const { unmount: leave } = render(Page);
		await vi.waitFor(() => {
			expect(rpc.payloads('status')).toHaveLength(1);
		});

		leave();
		gate.open();
		await vi.advanceTimersByTimeAsync(WINDOW_MS);

		expect(requests(oldDir)).toBe(0);
	});

	it('ends when the player is asked for another folder before a request was answered', async () => {
		const answer = holdFirstStatus();
		await mountIdlePage();

		await openSetup();
		answer(gameRuns);
		await vi.advanceTimersByTimeAsync(WINDOW_MS);

		expect(requests(oldDir)).toBe(1);
	});

	it('goes on for the new folder only, after a switch before a request was answered', async () => {
		const answer = holdFirstStatus();
		await mountIdlePage();

		await switchFolder(user);
		answer(gameRuns);
		const before = requests(newDir);
		await vi.advanceTimersByTimeAsync(WINDOW_MS);

		expect(requests(newDir)).toBeGreaterThan(before);
		expect(requests(oldDir)).toBe(1);
	});

	it('shows no late answer of the old folder in the new one', async () => {
		const answer = holdFirstStatus();
		await mountIdlePage();

		await switchFolder(user);
		answer(gameRuns);
		await settle();

		expect(screen.queryByText(paused)).toBeNull();
		expect(screen.getByRole('checkbox', { name: 'Select Epsilon' })).toBeEnabled();
	});

	it('asks no more often when the player picks the same folder again', async () => {
		const answer = holdFirstStatus();
		await mountIdlePage();

		await openSetup();
		await enterFolder(user, oldDir);
		await screen.findByLabelText('Select Gamma');
		answer(launchStatus());
		await settle();
		const before = requests(oldDir);
		await vi.advanceTimersByTimeAsync(WINDOW_MS);

		// An idle game is asked for every ten seconds.
		expect(requests(oldDir) - before).toBeGreaterThan(0);
		expect(requests(oldDir) - before).toBeLessThanOrEqual(3);
	});
});
