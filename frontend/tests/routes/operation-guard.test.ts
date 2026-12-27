/**
 * Component tests for the one rule that mods are changed by one operation at a time.
 *
 * Setup: the mods page is mounted beside the settings, the history or the
 * profiles page, against a stand-in backend whose catalog, installed mods and
 * SPT version change once an operation worked. Two gates hold the operation of
 * the page and the "Update all" run, so either can be going while the other one
 * is asked for. Assertions read the buttons and what reached the backend.
 * Reason: every page starts its operations on its own, and only two mounted
 * pages show whether they know of each other.
 */

import { cleanup, render, screen, waitFor, within } from '@testing-library/svelte';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import type { CatalogEntry, SptReleaseInfo } from '$lib/api/client';
import { clearFilter } from '$lib/filterstate';
import { requestIntent, takeIntents } from '$lib/intents';
import { setGameDir, setSubNav } from '$lib/shellstate';
import { invalidate } from '$lib/viewcache';

import ModsPage from '../../src/routes/+page.svelte';
import HistoryPage from '../../src/routes/history/+page.svelte';
import ProfilesPage from '../../src/routes/profile/+page.svelte';
import SettingsPage from '../../src/routes/settings/+page.svelte';
import { apiError } from '../support/errors';
import {
	catalogEntry,
	catalogMod,
	catalogVersion,
	commitInfo,
	launchStatus,
	localSource,
	modInfo,
	modSet,
	offeredMod,
	profileSummary,
	sptReleaseList,
	statusReport,
	updateResult
} from '../support/factories';
import { candidate, suggestion } from '../support/links';
import { restorePlan, restoreResult } from '../support/restore';
import { rpc } from '../support/rpc';

vi.mock('$lib/api/transport', async (importOriginal) => {
	const { transportMock } = await import('../support/rpc');
	return transportMock(await importOriginal<typeof import('$lib/api/transport')>());
});

vi.mock('$app/navigation', () => ({ goto: vi.fn(() => Promise.resolve()) }));
vi.mock('$app/state', () => ({ page: { url: new URL('http://localhost/settings') } }));
vi.mock('@tauri-apps/plugin-dialog', () => ({ open: vi.fn(), save: vi.fn() }));
vi.mock('@tauri-apps/plugin-opener', () => ({ openUrl: vi.fn() }));
vi.mock('@tauri-apps/plugin-fs', () => ({ writeTextFile: vi.fn() }));
vi.mock('@tauri-apps/plugin-clipboard-manager', () => ({ writeText: vi.fn() }));
vi.mock('@tauri-apps/api/app', () => ({ getVersion: vi.fn(() => Promise.resolve('1.2.3')) }));
vi.mock('@tauri-apps/plugin-process', () => ({ relaunch: vi.fn() }));
vi.mock('@tauri-apps/plugin-updater', () => ({ check: vi.fn(() => Promise.resolve(null)) }));

type User = ReturnType<typeof userEvent.setup>;
type Outcome = 'succeeds' | 'fails';

const OUTCOMES: Outcome[] = ['succeeds', 'fails'];
const FOLDER = '/home/me/projects/MyMod';
const FAILURE = 'The disk is full.';

const NEWER: SptReleaseInfo = {
	version: '4.2.0',
	client_build: '42000',
	published_at: '2026-01-15T00:00:00Z',
	url: 'https://sp-mod.com/spt/4.2.0',
	downloadable: true,
	content_length: 1024,
	installed: false,
	newer: true,
	new_installation_reason: ''
};

const incomplete = apiError('The set is incomplete.', 'MOD_SET_INCOMPLETE', {
	missing: ['Alpha']
});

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

let folderCount = 0;
let gameDir = '';
/** Whether the operation of the page worked, which changes what the backend holds. */
let changed = false;
let runGate = createGate();
let operationGate = createGate();
let modsRoot: HTMLElement;
let pageRoot: HTMLElement;

function outdated(id: number, name: string): CatalogEntry {
	return catalogEntry({
		mod: catalogMod({ id, name }),
		state: 'update_available',
		installed_version: '1.0.0',
		latest_version: catalogVersion({ version: '2.0.0' })
	});
}

function catalog(): CatalogEntry[] {
	return changed ? [outdated(3, 'Gamma'), outdated(4, 'Delta')] : [outdated(3, 'Gamma')];
}

/** Gives everything that is able to go on the time to do so. */
async function settle(): Promise<void> {
	for (let turn = 0; turn < 20; turn += 1) {
		await new Promise((resolve) => setTimeout(resolve, 0));
	}
}

function pageButton(name: string | RegExp): HTMLElement {
	return within(pageRoot).getByRole('button', { name });
}

function dialogButton(name: string): HTMLElement {
	return within(within(pageRoot).getByRole('dialog')).getByRole('button', { name });
}

function localButton(name: string): HTMLElement {
	const section = within(pageRoot).getByRole('heading', { name: 'Local mods' }).closest('section');
	if (section === null) {
		throw new Error('the local mods section is not rendered');
	}
	return within(section).getByRole('button', { name });
}

/** The button of the one history entry, not its namesake in the dialog. */
function entryButton(name: string): HTMLElement {
	return within(within(pageRoot).getByRole('list')).getByRole('button', { name });
}

function updateAllButton(): HTMLElement {
	return within(modsRoot).getByRole('button', { name: /^(Updating…|Update all \(\d+\))$/ });
}

interface Operation {
	id: string;
	page: typeof SettingsPage | typeof HistoryPage | typeof ProfilesPage;
	/** The backend call the operation consists of, or starts with. */
	call: string;
	answer: unknown;
	/** The button the operation begins at. */
	entry: () => HTMLElement;
	/** Goes as far as the last click before the operation starts. */
	prepare?: (user: User) => Promise<void>;
	/** The button of that last click, where it is not the first one. */
	confirm?: () => HTMLElement;
}

/** Opens the dialog behind the first button of an operation. */
function viaDialog(entry: () => HTMLElement): (user: User) => Promise<void> {
	return async (user) => {
		await user.click(entry());
		await within(pageRoot).findByRole('dialog');
	};
}

const restoreEntry = (): HTMLElement => pageButton('Go back to the state at setup');
const updateEntry = (): HTMLElement => {
	const row = within(pageRoot).getByRole('link', { name: '4.2.0' }).closest('tr');
	return within(row as HTMLElement).getByRole('button', { name: 'Update' });
};
const undoEntry = (): HTMLElement => pageButton('Undo the last SPT change');
const fikaEntry = (): HTMLElement => pageButton('Install Fika (server mod + client plugin)');
const hostEntry = (): HTMLElement => pageButton("Use the host's mods");
const launchEntry = (): HTMLElement => pageButton('Launch');

const sptResult = { previous_version: '4.1.0', version: '4.2.0', commit: 'c0ffee', files: [] };
const installAnswer = { plan: { spt_version: '4.1.0', entries: [] }, installed: [], operation_id: 'op' };
const appliedSet = {
	name: 'Host night',
	enabled: [],
	disabled: [],
	missing: [],
	notices: [],
	operation_id: 'op'
};

async function pasteHostCode(user: User): Promise<void> {
	await user.type(within(pageRoot).getByLabelText('Host mod set share code'), 'sptmod:host');
}

/** The operations that can change which SPT version the folder has. */
const SPT_OPERATIONS: Operation[] = [
	{
		id: 'going back to the setup',
		page: SettingsPage,
		call: 'restore_setup',
		answer: restoreResult(),
		entry: restoreEntry,
		prepare: viaDialog(restoreEntry),
		confirm: () => dialogButton('Go back')
	},
	{
		id: 'changing the SPT version',
		page: SettingsPage,
		call: 'apply_spt_release',
		answer: { ...sptResult, operation_id: 'op' },
		entry: updateEntry,
		prepare: viaDialog(updateEntry),
		confirm: () => dialogButton('Continue')
	},
	{
		id: 'undoing the SPT change',
		page: SettingsPage,
		call: 'revert_spt_update',
		answer: sptResult,
		entry: undoEntry,
		prepare: viaDialog(undoEntry),
		confirm: () => dialogButton('Continue')
	}
];

const OPERATIONS: Operation[] = [
	...SPT_OPERATIONS,
	{
		id: 'installing Fika',
		page: SettingsPage,
		call: 'install_mod',
		answer: installAnswer,
		entry: fikaEntry,
		prepare: viaDialog(fikaEntry),
		confirm: () => dialogButton('Install')
	},
	{
		id: 'installing from an own folder',
		page: SettingsPage,
		call: 'install_local_source',
		answer: { mod: modInfo(), archive: '', replaced: false, files: [], warnings: [], operation_id: '' },
		entry: () => localButton('Install')
	},
	{
		id: 'taking an own folder off the list',
		page: SettingsPage,
		call: 'remove_local_source',
		answer: [],
		entry: () => localButton('Remove'),
		prepare: viaDialog(() => localButton('Remove')),
		confirm: () => dialogButton('Remove')
	},
	{
		id: "using the host's mods",
		page: SettingsPage,
		call: 'apply_mod_set',
		answer: appliedSet,
		entry: hostEntry,
		prepare: pasteHostCode
	},
	{
		id: "installing what the host's set is missing",
		page: SettingsPage,
		call: 'install_mod',
		answer: installAnswer,
		entry: hostEntry,
		prepare: async (user) => {
			rpc.rejects('apply_mod_set', incomplete);
			await pasteHostCode(user);
			await user.click(hostEntry());
			await within(pageRoot).findByRole('dialog', { name: 'Mods are missing' });
			rpc.returns('apply_mod_set', appliedSet);
		},
		confirm: () => dialogButton('Install the missing mods')
	},
	{
		id: 'installing the missing mods of a list',
		page: SettingsPage,
		call: 'import_list',
		answer: { missing: [], different: [], extra: [], installed: [] },
		entry: () => pageButton('Install missing mods'),
		prepare: async (user) => {
			await user.type(within(pageRoot).getByLabelText('Mod list content'), 'Alpha 1.2.0');
			await user.click(pageButton('Compare'));
			await within(pageRoot).findByRole('heading', { name: /^Missing/ });
		}
	},
	...(['Disable', 'Remove'] as const).map((name) => ({
		id: `${name} in the history`,
		page: HistoryPage,
		call: `${name.toLowerCase()}_mod`,
		answer: { name: 'gamma' },
		entry: () => entryButton(name),
		prepare: viaDialog(() => entryButton(name)),
		confirm: () => dialogButton(name)
	})),
	{
		id: 'Remove anyway in the history',
		page: HistoryPage,
		call: 'remove_mod',
		answer: { name: 'gamma' },
		entry: () => entryButton('Remove'),
		prepare: async (user) => {
			rpc.rejects('remove_mod', apiError('Another mod needs it.', 'DEPENDENCY'));
			await user.click(entryButton('Remove'));
			await user.click(dialogButton('Remove'));
			await within(pageRoot).findByRole('button', { name: 'Remove anyway' });
		},
		confirm: () => dialogButton('Remove anyway')
	},
	{
		id: 'launching a profile',
		page: ProfilesPage,
		call: 'launch_profile',
		answer: { profile_id: 'aaa', nickname: 'Nikita' },
		entry: launchEntry
	},
	{
		id: 'installing what the set of a profile is missing',
		page: ProfilesPage,
		call: 'install_mod',
		answer: installAnswer,
		entry: launchEntry,
		prepare: async (user) => {
			rpc.rejects('launch_profile', incomplete);
			await user.click(launchEntry());
			await within(pageRoot).findByRole('dialog', { name: 'Mods are missing' });
		},
		confirm: () => dialogButton('Install the missing mods')
	}
];

/** Mounts the mods page beside `page`, and waits until both are idle. */
async function mountBeside(page: Operation['page']): Promise<void> {
	render(ModsPage, { target: modsRoot });
	render(page, { target: pageRoot });
	await waitFor(() => {
		expect(updateAllButton()).toBeEnabled();
	});
	await settle();
}

async function startRun(user: User): Promise<void> {
	await user.click(updateAllButton());
	await waitFor(() => {
		expect(rpc.payloads('update_mod')).toHaveLength(1);
	});
}

/** Lets the operation wait for its gate, and change the backend if it works. */
function holdOperation({ call, answer }: Operation, outcome: Outcome): void {
	rpc.handle(call, async () => {
		await operationGate.opened;
		if (outcome === 'fails') {
			throw apiError(FAILURE, 'DISK_FULL');
		}
		changed = true;
		return answer;
	});
}

beforeEach(() => {
	folderCount += 1;
	gameDir = `/games/guard-${folderCount}`;
	changed = false;
	runGate = createGate();
	operationGate = createGate();
	modsRoot = document.body.appendChild(document.createElement('div'));
	pageRoot = document.body.appendChild(document.createElement('div'));
	localStorage.setItem('sptmod.game_dir', gameDir);

	rpc.handle('status', () => statusReport({ spt_version: changed ? '4.2.0' : '4.1.0' }));
	rpc.handle('browse_catalog', catalog);
	rpc.handle('list_mods', () =>
		catalog().map(({ mod }) => modInfo({ name: mod.name.toLowerCase(), forge_id: String(mod.id) }))
	);
	rpc.returns('list_favorites', { mod_ids: [] });
	rpc.returns('launch_status', launchStatus());
	rpc.returns('sync_catalog', {
		new_mods: 0,
		updated_mods: 0,
		new_versions: 0,
		updated_versions: 0,
		pages: 1,
		full: false,
		operation_id: 'op'
	});
	rpc.handle('update_mod', async () => {
		await runGate.opened;
		return updateResult();
	});

	rpc.returns('list_spt_releases', sptReleaseList({ releases: [NEWER] }));
	rpc.returns('check_spt_compatibility', {
		spt_version: '4.2.0',
		compatible: [],
		incompatible: [],
		skipped: [],
		checked: true,
		notice: ''
	});
	rpc.returns('plan_spt_undo', {
		available: true,
		from_version: '4.1.0',
		to_version: '4.0.0',
		date: null,
		reason: ''
	});
	rpc.returns('plan_restore_setup', restorePlan());
	rpc.handle('list_local_sources', () =>
		changed ? [] : [localSource({ folder: FOLDER, mods: [offeredMod()] })]
	);
	rpc.returns('get_fika_settings', { role: 'none', host_address: '', base_url: '' });
	rpc.returns('plan_fika_install', {
		server_mod_id: 47,
		client_mod_id: 48,
		plan: { spt_version: '4.1.0', entries: [] }
	});
	const set = modSet({
		name: 'Host night',
		entries: [{ forge_id: '47', name: 'Alpha', version: '1.0.0', enabled: true }]
	});
	rpc.returns('import_mod_set', set);
	rpc.returns('import_list', { missing: [], different: [], extra: [], installed: [] });

	rpc.returns('history', [commitInfo({ trailers: { Mod: 'gamma', 'Mod-State': 'installed' } })]);
	rpc.returns('list_profiles', [
		profileSummary({ profile_id: 'aaa', file: 'aaa.json', nickname: 'Nikita' })
	]);
	rpc.returns('check_profiles', { residues: {}, warnings: [] });
	rpc.returns('list_mod_sets', {
		sets: [set],
		bindings: [{ profile_id: 'aaa', set_name: 'Host night' }]
	});
	rpc.returns('plan_mod_set', {
		name: 'Host night',
		enable: [],
		disable: [],
		missing: [],
		different: [],
		unchanged: []
	});
});

afterEach(async () => {
	runGate.open();
	operationGate.open();
	await settle();
	cleanup();
	modsRoot.remove();
	pageRoot.remove();
	rpc.reset();
	invalidate(gameDir);
	clearFilter();
	setSubNav([], null);
	setGameDir(null);
	takeIntents(['snapshot', 'launch', 'sync', 'update-all', 'change-folder', 'reveal-mod']);
});

describe('an operation of another page during "Update all"', () => {
	it.each(OPERATIONS)('waits: $id', async (operation) => {
		const user = userEvent.setup();
		const confirm = operation.confirm ?? operation.entry;
		await mountBeside(operation.page);
		await operation.prepare?.(user);
		await waitFor(() => {
			expect(confirm()).toBeEnabled();
		});
		await settle();
		holdOperation(operation, 'succeeds');
		const before = rpc.payloads(operation.call).length;
		await startRun(user);

		expect(operation.entry()).toBeDisabled();
		expect(confirm()).toBeDisabled();
		await user.click(confirm());
		await settle();
		expect(rpc.payloads(operation.call)).toHaveLength(before);

		runGate.open();
		await waitFor(() => {
			expect(updateAllButton()).toBeEnabled();
			expect(confirm()).toBeEnabled();
		});
		await user.click(confirm());
		await waitFor(() => {
			expect(rpc.payloads(operation.call).slice(before)).toEqual([
				expect.objectContaining({ path: gameDir })
			]);
		});
	});
});

describe('"Update all" during an operation of another page', () => {
	const CASES = OPERATIONS.flatMap((operation) =>
		OUTCOMES.map((outcome) => ({ id: operation.id, operation, outcome }))
	);

	it.each(CASES)('waits until it $outcome: $id', async ({ operation, outcome }) => {
		const user = userEvent.setup();
		const confirm = operation.confirm ?? operation.entry;
		await mountBeside(operation.page);
		await operation.prepare?.(user);
		await waitFor(() => {
			expect(confirm()).toBeEnabled();
		});
		await settle();
		holdOperation(operation, outcome);
		const before = rpc.payloads(operation.call).length;
		await user.click(confirm());
		await waitFor(() => {
			expect(rpc.payloads(operation.call)).toHaveLength(before + 1);
		});

		expect(updateAllButton()).toBeDisabled();
		requestIntent({ kind: 'update-all' });
		await settle();
		expect(rpc.payloads('update_mod')).toEqual([]);

		operationGate.open();
		const count = outcome === 'succeeds' ? 2 : 1;
		await waitFor(() => {
			expect(updateAllButton()).toHaveTextContent(`Update all (${count})`);
			expect(updateAllButton()).toBeEnabled();
		});
		runGate.open();
		await user.click(updateAllButton());
		await waitFor(() => {
			expect(rpc.payloads('update_mod')).toHaveLength(count);
		});
	});

	it.each(SPT_OPERATIONS)('shows the new SPT version on the mods page after $id', async (operation) => {
		const user = userEvent.setup();
		await mountBeside(operation.page);
		expect(within(modsRoot).getByRole('button', { name: 'SPT 4.1.0' })).toBeInTheDocument();
		await operation.prepare?.(user);
		holdOperation(operation, 'succeeds');
		operationGate.open();
		await waitFor(() => {
			expect(operation.confirm?.()).toBeEnabled();
		});

		await user.click((operation.confirm ?? operation.entry)());

		expect(await within(modsRoot).findByRole('button', { name: 'SPT 4.2.0' })).toBeInTheDocument();
	});

	it("shows the mods that were installed although others of the host's set failed", async () => {
		const user = userEvent.setup();
		rpc.returns(
			'import_mod_set',
			modSet({
				name: 'Host night',
				entries: [
					{ forge_id: '47', name: 'Alpha', version: '1.0.0', enabled: true },
					{ forge_id: '48', name: 'Beta', version: '1.0.0', enabled: true }
				]
			})
		);
		rpc.rejects(
			'apply_mod_set',
			apiError('The set is incomplete.', 'MOD_SET_INCOMPLETE', { missing: ['Alpha', 'Beta'] })
		);
		rpc.handle('install_mod', () => {
			if (changed) {
				throw apiError(FAILURE, 'DISK_FULL');
			}
			changed = true;
			return installAnswer;
		});
		await mountBeside(SettingsPage);
		await pasteHostCode(user);
		await user.click(hostEntry());
		await within(pageRoot).findByRole('dialog', { name: 'Mods are missing' });
		expect(updateAllButton()).toHaveTextContent('Update all (1)');

		await user.click(dialogButton('Install the missing mods'));

		await waitFor(() => {
			expect(updateAllButton()).toHaveTextContent('Update all (2)');
		});
		expect(rpc.payloads('install_mod')).toHaveLength(2);
		expect(
			within(pageRoot).getByText(`Some mods could not be installed. Beta: ${FAILURE}`)
		).toBeInTheDocument();
	});

	it('shows the own folders that are left after going back to the setup', async () => {
		const user = userEvent.setup();
		const [restore] = SPT_OPERATIONS;
		await mountBeside(restore.page);
		expect(within(pageRoot).getByText(FOLDER)).toBeInTheDocument();
		await restore.prepare?.(user);
		holdOperation(restore, 'succeeds');
		operationGate.open();

		await user.click(dialogButton('Go back'));

		expect(await within(pageRoot).findByText('No folders yet.')).toBeInTheDocument();
		expect(within(pageRoot).queryByText(FOLDER)).toBeNull();
	});
});

describe('why changes have to wait', () => {
	interface Case {
		id: string;
		page: Operation['page'];
		start: (user: User) => Promise<void>;
		/** Whether the operation is one of the mods page or of the page beside it. */
		startedOn: 'mods' | 'other';
	}

	const TRADER = 'user/mods/Trader';

	beforeEach(() => {
		rpc.handle('status', () =>
			statusReport({ manual_mods: [{ path: TRADER, files: [`${TRADER}/package.json`] }] })
		);
		rpc.handle('adopt_mod', async () => {
			await runGate.opened;
			return { mod: modInfo({ name: 'trader' }), files: [] };
		});
		rpc.handle('disable_mod', async () => {
			await runGate.opened;
			return { name: 'gamma', state: 'disabled' };
		});
		rpc.returns('suggest_links', {
			suggestions: [suggestion('own', [candidate(47, 'Alpha')])],
			notice: ''
		});
		rpc.handle('link_mods', async () => {
			await runGate.opened;
			return [];
		});
		rpc.handle('unlink_mod', async () => {
			await runGate.opened;
			return modInfo({ name: 'gamma', forge_id: '' });
		});
	});

	const modsRow = (): HTMLElement => {
		const row = within(modsRoot).getByRole('checkbox', { name: 'Select Gamma' }).closest('[role="row"]');
		return row as HTMLElement;
	};

	const CASES: Case[] = [
		...[
			{ id: 'the settings', page: SettingsPage },
			{ id: 'the history', page: HistoryPage },
			{ id: 'the profiles', page: ProfilesPage }
		].map(({ id, page }) => ({
			id: `"Update all" beside ${id}`,
			page,
			start: startRun,
			startedOn: 'mods' as const
		})),
		{
			id: 'a bulk run beside the settings',
			page: SettingsPage,
			start: async (user) => {
				await user.click(within(modsRow()).getByRole('checkbox'));
				await user.click(within(modsRoot).getByRole('button', { name: 'Disable (1)' }));
			},
			startedOn: 'mods'
		},
		{
			id: 'a row operation beside the settings',
			page: SettingsPage,
			start: (user) => user.click(within(modsRow()).getByRole('button', { name: 'Disable' })),
			startedOn: 'mods'
		},
		{
			id: 'an adoption beside the settings',
			page: SettingsPage,
			start: (user) =>
				user.click(within(modsRoot).getByRole('button', { name: `Adopt ${TRADER}` })),
			startedOn: 'mods'
		},
		{
			id: 'linking a mod beside the settings',
			page: SettingsPage,
			start: async (user) => {
				await user.click(within(modsRoot).getByRole('button', { name: 'Review' }));
				await user.click(within(modsRoot).getByRole('button', { name: 'Link 1 mod' }));
			},
			startedOn: 'mods'
		},
		{
			id: 'removing a link beside the settings',
			page: SettingsPage,
			start: async (user) => {
				await user.click(within(modsRow()).getByRole('button', { name: 'Remove Forge link' }));
				await user.click(within(modsRoot).getByRole('button', { name: 'Remove link' }));
			},
			startedOn: 'mods'
		},
		...OPERATIONS.map((operation) => ({
			id: `${operation.id} beside the mods page`,
			page: operation.page,
			start: async (user: User) => {
				await operation.prepare?.(user);
				await settle();
				holdOperation(operation, 'succeeds');
				await user.click((operation.confirm ?? operation.entry)());
			},
			startedOn: 'other' as const
		}))
	];

	/** How often the mods page and the page beside it say that mods are being changed. */
	function reasons(): { mods: number; other: number } {
		const count = (root: HTMLElement): number =>
			within(root).queryAllByText(/Mods are being changed right now/).length;
		return { mods: count(modsRoot), other: count(pageRoot) };
	}

	it.each(CASES)('is said once, and only on the other page, during $id', async (example) => {
		const user = userEvent.setup();
		await mountBeside(example.page);
		expect(reasons()).toEqual({ mods: 0, other: 0 });

		await example.start(user);
		await settle();
		expect(updateAllButton()).toBeDisabled();
		expect(reasons()).toEqual(
			example.startedOn === 'mods' ? { mods: 0, other: 1 } : { mods: 1, other: 0 }
		);

		runGate.open();
		operationGate.open();
		await waitFor(() => {
			expect(updateAllButton()).toBeEnabled();
		});
		await settle();
		expect(reasons()).toEqual({ mods: 0, other: 0 });
	});

	it.each(CASES.filter(({ startedOn }) => startedOn === 'mods'))(
		'is said on the mods page once that is opened anew during $id',
		async (example) => {
			const user = userEvent.setup();
			const { unmount: leave } = render(ModsPage, { target: modsRoot });
			render(example.page, { target: pageRoot });
			await waitFor(() => {
				expect(updateAllButton()).toBeEnabled();
			});
			await settle();
			await example.start(user);
			await settle();

			leave();
			modsRoot.remove();
			modsRoot = document.body.appendChild(document.createElement('div'));
			render(ModsPage, { target: modsRoot });
			await within(modsRoot).findByRole('checkbox', { name: 'Select Gamma' });
			await settle();
			expect(reasons()).toEqual({ mods: 1, other: 1 });

			runGate.open();
			await waitFor(() => {
				expect(reasons()).toEqual({ mods: 0, other: 0 });
			});
		}
	);
});

describe('the dialog about missing mods during "Update all"', () => {
	const REASON = /being changed/i;
	const ANSWERS = ['Install the missing mods', 'Play without them'];
	const PAGES = [
		{
			id: 'settings',
			operation: "installing what the host's set is missing",
			ignoring: { call: 'apply_mod_set', answer: appliedSet, payload: { ignore_missing: true } }
		},
		{
			id: 'profiles',
			operation: 'installing what the set of a profile is missing',
			ignoring: {
				call: 'launch_profile',
				answer: { profile_id: 'aaa', nickname: 'Nikita' },
				payload: { mod_set: 'ignore_missing' }
			}
		}
	];

	/** Opens the dialog of the page, whose calls all work from then on. */
	async function openDialog(user: User, { operation, ignoring }: (typeof PAGES)[number]): Promise<void> {
		const opening = OPERATIONS.find(({ id }) => id === operation);
		if (opening?.prepare === undefined) {
			throw new Error(`no operation called ${operation}`);
		}
		await mountBeside(opening.page);
		await opening.prepare(user);
		rpc.returns('install_mod', installAnswer);
		rpc.returns(ignoring.call, ignoring.answer);
		await settle();
	}

	it.each(PAGES)('offers neither answer on the $id page, and says why', async (page) => {
		const user = userEvent.setup();
		await openDialog(user, page);
		const dialog = within(pageRoot).getByRole('dialog', { name: 'Mods are missing' });
		expect(within(dialog).queryByText(REASON)).toBeNull();

		await startRun(user);

		const before = rpc.payloads(page.ignoring.call).length;
		for (const answer of ANSWERS) {
			expect(dialogButton(answer)).toBeDisabled();
			await user.click(dialogButton(answer));
		}
		await settle();
		expect(rpc.payloads('install_mod')).toEqual([]);
		expect(rpc.payloads(page.ignoring.call)).toHaveLength(before);
		expect(within(dialog).getByText(REASON)).toBeInTheDocument();

		runGate.open();
		await waitFor(() => {
			for (const answer of ANSWERS) {
				expect(dialogButton(answer)).toBeEnabled();
			}
		});
		expect(within(dialog).queryByText(REASON)).toBeNull();
	});

	it.each(
		PAGES.flatMap((page) => [
			{ id: page.id, page, button: ANSWERS[0], call: 'install_mod', payload: { mod_id_or_name: 47 } },
			{ id: page.id, page, button: ANSWERS[1], ...page.ignoring }
		])
	)('follows "$button" on the $id page afterwards', async ({ page, button, call, payload }) => {
		const user = userEvent.setup();
		await openDialog(user, page);
		await startRun(user);
		runGate.open();
		await waitFor(() => {
			expect(dialogButton(button)).toBeEnabled();
			expect(updateAllButton()).toBeEnabled();
		});
		const before = rpc.payloads(call).length;

		await user.click(dialogButton(button));

		await waitFor(() => {
			expect(rpc.payloads(call).slice(before)).toEqual([
				expect.objectContaining({ path: gameDir, ...payload })
			]);
		});
	});
});

describe('the profiles page during "Update all"', () => {
	const REASON = /Mods are being changed right now/;

	it('says why nothing can be launched, also when the palette asks for it', async () => {
		const user = userEvent.setup();
		rpc.returns('launch_profile', { profile_id: 'aaa', nickname: 'Nikita' });
		await mountBeside(ProfilesPage);
		expect(within(pageRoot).queryByText(REASON)).toBeNull();
		await startRun(user);

		requestIntent({ kind: 'launch', profileId: 'aaa' });
		await settle();

		expect(rpc.payloads('launch_profile')).toEqual([]);
		expect(within(pageRoot).getByText(REASON)).toBeInTheDocument();

		runGate.open();
		await waitFor(() => {
			expect(within(pageRoot).queryByText(REASON)).toBeNull();
		});
		requestIntent({ kind: 'launch', profileId: 'aaa' });
		expect(
			await within(pageRoot).findByText('The game is starting for Nikita.')
		).toBeInTheDocument();
	});

	it('lets a Fika client connect only after the run', async () => {
		const user = userEvent.setup();
		rpc.returns('get_fika_settings', {
			role: 'client',
			host_address: '192.168.1.20',
			base_url: 'https://192.168.1.20:6969'
		});
		rpc.returns('list_host_profiles', [
			{
				profile_id: 'hhh',
				username: 'host-user',
				nickname: 'Guest',
				level: 7,
				side: 'Bear',
				has_password: false
			}
		]);
		await mountBeside(ProfilesPage);
		const connect = await within(pageRoot).findByRole('button', {
			name: 'Connect to 192.168.1.20'
		});
		expect(connect).toBeEnabled();

		await startRun(user);
		expect(connect).toBeDisabled();

		runGate.open();
		await waitFor(() => {
			expect(connect).toBeEnabled();
		});
	});

	it('still lets the player stop the game', async () => {
		const user = userEvent.setup();
		rpc.returns(
			'launch_status',
			launchStatus({ client_running: true, client_stoppable: true, profile_id: 'aaa' })
		);
		rpc.returns('stop_game', { server_stopped: false, client_stopped: true, message: 'Closed.' });
		await mountBeside(ProfilesPage);
		await startRun(user);

		expect(await within(pageRoot).findByRole('button', { name: 'Stop' })).toBeEnabled();
		await user.click(pageButton('Stop'));
		await user.click(dialogButton('Close the game'));

		expect(await within(pageRoot).findByText('Closed.')).toBeInTheDocument();
		expect(rpc.payloads('stop_game')).toEqual([{ path: gameDir }]);
	});
});
