/**
 * Component tests for the mod browser.
 *
 * Setup: `ModsView` is mounted with canned catalog, install and favorite
 * answers. Assertions read the rendered rows, the shared filter state and the
 * payloads the real `$lib/api/client` produced. Reason: the view is the place
 * where filter, selection and bulk actions meet the backend, and only the
 * mounted component shows whether a filter change reaches the rows and whether
 * a bulk action addresses a mod by its install name.
 */

import { render, screen, within } from '@testing-library/svelte';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import type { CatalogEntry, ModInfo } from '$lib/api/client';
import { clearFilter } from '$lib/filterstate';
import { setSubNav } from '$lib/shellstate';
import type { UpdateTarget } from '$lib/updateall';
import { invalidate } from '$lib/viewcache';

import ModsView from '$lib/components/ModsView.svelte';
import { apiError } from '../support/errors';
import {
	catalogEntry,
	catalogMod,
	catalogVersion,
	modInfo,
	statusReport,
	updateResult,
	warning
} from '../support/factories';
import { rpc } from '../support/rpc';

vi.mock('$lib/api/transport', async (importOriginal) => {
	const { transportMock } = await import('../support/rpc');
	return transportMock(await importOriginal<typeof import('$lib/api/transport')>());
});

const GAME_DIR = '/games/SPT';

const alpha = catalogEntry({
	mod: catalogMod({ id: 1, name: 'Alpha', author: 'Ada', category: 'Gameplay' })
});

const beta = catalogEntry({
	mod: catalogMod({ id: 2, name: 'Beta', author: 'Bo', category: 'Weapons', downloads: 900 }),
	state: 'installed',
	installed_version: '1.0.0'
});

interface ViewStubs {
	catalog?: CatalogEntry[];
	mods?: ModInfo[];
	favorites?: number[];
}

function stubView(stubs: ViewStubs = {}): void {
	rpc.returns('browse_catalog', stubs.catalog ?? [alpha, beta]);
	rpc.returns('status', statusReport());
	rpc.returns('list_mods', stubs.mods ?? []);
	rpc.returns('list_favorites', { mod_ids: stubs.favorites ?? [] });
}

interface Recorded {
	busy: boolean[];
	updatable: UpdateTarget[][];
}

function mount(): Recorded {
	const recorded: Recorded = { busy: [], updatable: [] };
	render(ModsView, {
		props: {
			path: GAME_DIR,
			refreshKey: 0,
			locked: false,
			sptVersion: '4.1.0',
			onbusy: (busy: boolean) => recorded.busy.push(busy),
			onupdatable: (targets: UpdateTarget[]) => recorded.updatable.push(targets)
		}
	});
	return recorded;
}

/**
 * The quick-tab strip. `Installed` is also the label of a sort column, so the
 * tabs have to be addressed inside their own strip.
 */
function quickTabs(): HTMLElement {
	const strip = screen.getByRole('button', { name: 'Favorites' }).parentElement;
	if (strip === null) {
		throw new Error('the quick tabs are not rendered');
	}
	return strip;
}

/** The mod names of the rendered rows, in the order the grid shows them. */
function rowNames(): string[] {
	return screen
		.getAllByRole('checkbox')
		.slice(1)
		.map((box) => (box.getAttribute('aria-label') ?? '').replace('Select ', ''));
}

afterEach(() => {
	rpc.reset();
	invalidate(GAME_DIR);
	clearFilter();
	setSubNav([], null);
});

describe('loading the catalog', () => {
	it('browses the whole catalog and leaves the compatibility filter to the client', async () => {
		stubView();
		mount();

		expect(await screen.findByText('Alpha')).toBeInTheDocument();
		expect(rpc.payloads('browse_catalog')).toEqual([
			{ path: GAME_DIR, filter: 'all', compatible_only: false }
		]);
	});

	it('shows a row per catalog entry with its versions and its state', async () => {
		stubView();
		mount();

		expect(await screen.findByLabelText('Select Beta')).toBeInTheDocument();
		const grid = screen.getByRole('grid', { name: 'Mods' });
		expect(within(grid).getByText('Active')).toBeInTheDocument();
		expect(within(grid).getByText('Not installed')).toBeInTheDocument();
		expect(screen.getByText('2 results')).toBeInTheDocument();
	});

	it('reports the mods with a newer version to the page that embeds it', async () => {
		const updatable = catalogEntry({
			mod: catalogMod({ id: 3, name: 'Gamma' }),
			state: 'update_available',
			installed_version: '1.0.0',
			latest_version: catalogVersion({ version: '2.0.0' })
		});
		stubView({
			catalog: [alpha, updatable],
			mods: [modInfo({ name: 'gamma-trailer', forge_id: '3', state: 'installed' })]
		});
		const recorded = mount();

		expect(await screen.findByText('Gamma')).toBeInTheDocument();
		expect(recorded.updatable.at(-1)).toEqual([
			{ name: 'gamma-trailer', installedVersion: '1.0.0', newVersion: '2.0.0' }
		]);
	});

	it('shows the failure message when the catalog cannot be read', async () => {
		stubView();
		rpc.rejects('browse_catalog', apiError('The catalog cache is broken.', 'CACHE_BROKEN'));
		mount();

		expect(await screen.findByText('The catalog cache is broken.')).toBeInTheDocument();
		expect(screen.getByText('No mods match the current filters.')).toBeInTheDocument();
	});

	it('hides entries the catalog has no compatible version for', async () => {
		stubView({
			catalog: [alpha, catalogEntry({ mod: catalogMod({ id: 9, name: 'Old' }), latest_version: null })]
		});
		mount();

		expect(await screen.findByText('Alpha')).toBeInTheDocument();
		expect(screen.queryByText('Old')).toBeNull();
		expect(screen.getByText('1 result')).toBeInTheDocument();
	});
});

describe('selecting rows', () => {
	it('counts the rows the player picked', async () => {
		const user = userEvent.setup();
		stubView();
		mount();

		await user.click(await screen.findByRole('checkbox', { name: 'Select Alpha' }));

		expect(await screen.findByText('1 selected')).toBeInTheDocument();
	});

	it('takes every visible row with the header checkbox and drops them all again', async () => {
		const user = userEvent.setup();
		stubView();
		mount();

		await screen.findByLabelText('Select Alpha');
		const header = screen.getAllByRole('checkbox')[0];
		expect(header).toHaveAccessibleName('Select all mods');

		await user.click(header);
		expect(await screen.findByText('2 selected')).toBeInTheDocument();

		await user.click(screen.getAllByRole('checkbox')[0]);
		expect(screen.queryByText('2 selected')).toBeNull();
	});

	it('forgets a selected row that the filter hides', async () => {
		const user = userEvent.setup();
		stubView();
		mount();

		await user.click(await screen.findByRole('checkbox', { name: 'Select Alpha' }));
		expect(await screen.findByText('1 selected')).toBeInTheDocument();

		await user.click(within(quickTabs()).getByRole('button', { name: 'Installed' }));

		expect(await screen.findByText('1 result')).toBeInTheDocument();
		expect(screen.queryByText('1 selected')).toBeNull();
	});

	it('clears the selection on request', async () => {
		const user = userEvent.setup();
		stubView();
		mount();

		await user.click(await screen.findByRole('checkbox', { name: 'Select Alpha' }));
		await user.click(await screen.findByRole('button', { name: 'Clear selection' }));

		expect(screen.queryByText('1 selected')).toBeNull();
	});
});

describe('bulk actions', () => {
	const disabledMod = modInfo({ name: 'beta-trailer', forge_id: '2', state: 'disabled' });

	it('enables the picked mods by their install name, one after another', async () => {
		const user = userEvent.setup();
		stubView({
			catalog: [beta],
			mods: [{ ...disabledMod, name: 'Beta' }]
		});
		rpc.returns('enable_mod', { name: 'Beta', state: 'enabled' });
		mount();

		await user.click(await screen.findByRole('checkbox', { name: 'Select Beta' }));
		await user.click(await screen.findByRole('button', { name: 'Enable (1)' }));

		expect(rpc.payloads('enable_mod')).toEqual([{ path: GAME_DIR, name: 'Beta' }]);
	});

	it('disables the picked mods by the install trailer name, not the Forge name', async () => {
		const user = userEvent.setup();
		stubView({
			catalog: [beta],
			mods: [modInfo({ name: 'beta-trailer', forge_id: '2', state: 'installed' })]
		});
		rpc.returns('disable_mod', { name: 'beta-trailer', state: 'disabled' });
		mount();

		await user.click(await screen.findByRole('checkbox', { name: 'Select Beta' }));
		await user.click(await screen.findByRole('button', { name: 'Disable (1)' }));

		expect(rpc.payloads('disable_mod')).toEqual([{ path: GAME_DIR, name: 'beta-trailer' }]);
	});

	it('updates only the picked rows that carry a newer version', async () => {
		const user = userEvent.setup();
		const outdated = catalogEntry({
			mod: catalogMod({ id: 3, name: 'Gamma' }),
			state: 'update_available',
			installed_version: '1.0.0',
			latest_version: catalogVersion({ version: '2.0.0' })
		});
		stubView({
			catalog: [beta, outdated],
			mods: [
				modInfo({ name: 'beta-trailer', forge_id: '2', state: 'installed' }),
				modInfo({ name: 'gamma-trailer', forge_id: '3', state: 'installed' })
			]
		});
		rpc.returns('update_mod', updateResult({ name: 'gamma-trailer', version: '2.0.0' }));
		mount();

		await screen.findByLabelText('Select Gamma');
		await user.click(screen.getAllByRole('checkbox')[0]);
		await user.click(await screen.findByRole('button', { name: 'Update selected (1)' }));

		expect(rpc.payloads('update_mod')).toEqual([
			{ path: GAME_DIR, name: 'gamma-trailer', force: false, operation_id: null }
		]);
	});

	it('shows what the updates of the picked mods warn about until it is dismissed', async () => {
		const user = userEvent.setup();
		const outdated = catalogEntry({
			mod: catalogMod({ id: 3, name: 'Gamma' }),
			state: 'update_available',
			installed_version: '1.0.0',
			latest_version: catalogVersion({ version: '2.0.0' })
		});
		stubView({
			catalog: [outdated],
			mods: [modInfo({ name: 'gamma-trailer', forge_id: '3', state: 'installed' })]
		});
		rpc.returns(
			'update_mod',
			updateResult({ warnings: [warning('Your settings of Gamma were kept.')] })
		);
		mount();

		await user.click(await screen.findByRole('checkbox', { name: 'Select Gamma' }));
		await user.click(await screen.findByRole('button', { name: 'Update selected (1)' }));

		expect(await screen.findByText('Your settings of Gamma were kept.')).toBeInTheDocument();
		await user.click(screen.getByRole('button', { name: 'Got it' }));
		expect(screen.queryByText('Your settings of Gamma were kept.')).toBeNull();
	});

	it('names every mod the bulk run could not change', async () => {
		const user = userEvent.setup();
		stubView({
			catalog: [beta],
			mods: [{ ...disabledMod, name: 'Beta' }]
		});
		rpc.rejects('enable_mod', apiError('The files are gone.', 'MOD_MISSING'));
		mount();

		await user.click(await screen.findByRole('checkbox', { name: 'Select Beta' }));
		await user.click(await screen.findByRole('button', { name: 'Enable (1)' }));

		expect(
			await screen.findByText('Some mods could not be changed. Beta: The files are gone.')
		).toBeInTheDocument();
	});

	it('reports the busy state around the run to the page that embeds it', async () => {
		const user = userEvent.setup();
		stubView({
			catalog: [beta],
			mods: [{ ...disabledMod, name: 'Beta' }]
		});
		rpc.returns('enable_mod', { name: 'Beta', state: 'enabled' });
		const recorded = mount();

		await user.click(await screen.findByRole('checkbox', { name: 'Select Beta' }));
		await user.click(await screen.findByRole('button', { name: 'Enable (1)' }));

		expect(recorded.busy).toEqual([true, false]);
	});
});

describe('changing the folder while a bulk run is going', () => {
	it.each([
		{ label: 'Enable (2)', operation: 'enable_mod', state: 'disabled' as const },
		{ label: 'Disable (2)', operation: 'disable_mod', state: 'installed' as const },
		{ label: 'Update selected (2)', operation: 'update_mod', state: 'installed' as const }
	])('keeps $operation in the folder it started in', async ({ label, operation, state }) => {
		const user = userEvent.setup();
		const newDir = '/games/other';
		const names = ['Gamma', 'Delta'];
		stubView({
			catalog: names.map((name, index) =>
				catalogEntry({
					mod: catalogMod({ id: index + 3, name }),
					state: 'update_available',
					installed_version: '1.0.0',
					latest_version: catalogVersion({ version: '2.0.0' })
				})
			),
			mods: names.map((name, index) => modInfo({ name, forge_id: String(index + 3), state }))
		});
		let release: () => void = () => undefined;
		const released = new Promise<void>((resolve) => {
			release = resolve;
		});
		rpc.handle(operation, () => released);
		const props = {
			path: GAME_DIR,
			refreshKey: 0,
			locked: false,
			sptVersion: '4.1.0',
			onbusy: () => undefined,
			onupdatable: () => undefined
		};
		const { rerender } = render(ModsView, { props });
		await user.click(await screen.findByRole('checkbox', { name: 'Select Gamma' }));
		await user.click(screen.getByRole('checkbox', { name: 'Select Delta' }));
		await user.click(await screen.findByRole('button', { name: label }));

		await rerender({ ...props, path: newDir });
		release();
		await vi.waitFor(() => {
			expect(rpc.payloads(operation)).toHaveLength(2);
		});

		expect(rpc.payloads(operation)).toEqual(
			names.map((name): unknown => expect.objectContaining({ path: GAME_DIR, name }))
		);
		await vi.waitFor(() => {
			expect(screen.getByRole('checkbox', { name: 'Select Gamma' })).toBeEnabled();
		});
		invalidate(newDir);
	});
});

describe('answers of the old folder that arrive in the new one', () => {
	const NEW_DIR = '/games/other';
	const TRADER = 'user/mods/Trader';
	const PLUGIN = 'BepInEx/plugins/Plugin.dll';
	const outdated = catalogEntry({
		mod: catalogMod({ id: 3, name: 'Gamma' }),
		state: 'update_available',
		installed_version: '1.0.0',
		latest_version: catalogVersion({ version: '2.0.0' })
	});
	const props = {
		path: GAME_DIR,
		refreshKey: 0,
		locked: false,
		sptVersion: '4.1.0',
		onbusy: () => undefined,
		onupdatable: () => undefined
	};

	let answered: Promise<void> = Promise.resolve();
	let answer: () => void = () => undefined;

	beforeEach(() => {
		answered = new Promise<void>((resolve) => {
			answer = resolve;
		});
		stubView({ catalog: [outdated], mods: [modInfo({ name: 'gamma', forge_id: '3' })] });
	});

	afterEach(() => {
		invalidate(NEW_DIR);
	});

	function unmanagedOf(...paths: string[]): ReturnType<typeof statusReport> {
		return statusReport({ manual_mods: paths.map((path) => ({ path, files: [path] })) });
	}

	function adoptButtons(): string[] {
		return screen
			.queryAllByRole('button', { name: /^Adopt / })
			.map((button) => button.getAttribute('aria-label') ?? '');
	}

	it.each([
		{ id: 'a bulk update', select: true, button: 'Update selected (1)' },
		{ id: 'a row update', select: false, button: 'Update' }
	])('bring no warning of $id', async ({ select, button }) => {
		const user = userEvent.setup();
		rpc.handle('update_mod', async () => {
			await answered;
			return updateResult({ warnings: [warning('Your settings of Gamma were kept.')] });
		});
		const { rerender } = render(ModsView, { props });
		const box = await screen.findByRole('checkbox', { name: 'Select Gamma' });
		if (select) {
			await user.click(box);
		}
		await user.click(await screen.findByRole('button', { name: button }));
		await rerender({ ...props, path: NEW_DIR });

		answer();
		await vi.waitFor(() => {
			expect(screen.getByRole('checkbox', { name: 'Select Gamma' })).toBeEnabled();
			expect(screen.getByRole('button', { name: 'Update' })).toBeEnabled();
		});

		expect(rpc.payloads('update_mod')).toMatchObject([{ path: GAME_DIR, name: 'gamma' }]);
		expect(screen.queryByText('Your settings of Gamma were kept.')).toBeNull();
	});

	it.each([
		{ id: 'worked', fails: false },
		{ id: 'failed', fails: true }
	])('leave the unmanaged mods alone when an adoption $id', async ({ fails }) => {
		const user = userEvent.setup();
		rpc.returns('status', unmanagedOf(TRADER));
		rpc.handle('adopt_mod', async () => {
			await answered;
			if (fails) {
				throw apiError('The disk is full.', 'DISK_FULL');
			}
			return { mod: modInfo({ name: 'trader' }), files: [] };
		});
		const { rerender } = render(ModsView, { props });
		await user.click(await screen.findByRole('button', { name: `Adopt ${TRADER}` }));
		await rerender({ ...props, path: NEW_DIR });

		answer();
		await vi.waitFor(() => {
			expect(screen.getByRole('button', { name: `Adopt ${TRADER}` })).toBeEnabled();
		});

		expect(rpc.payloads('adopt_mod')).toEqual([{ path: GAME_DIR, target: TRADER }]);
		expect(screen.queryByText('The disk is full.')).toBeNull();
	});

	it('do not replace the list of unmanaged mods', async () => {
		rpc.handle('status', async (payload) => {
			if ((payload as { path: string }).path === NEW_DIR) {
				return unmanagedOf(PLUGIN);
			}
			await answered;
			return unmanagedOf(TRADER);
		});
		const { rerender } = render(ModsView, { props });
		await rerender({ ...props, path: NEW_DIR });
		await screen.findByRole('button', { name: `Adopt ${PLUGIN}` });

		answer();
		await new Promise((resolve) => setTimeout(resolve, 20));

		expect(adoptButtons()).toEqual([`Adopt ${PLUGIN}`]);
	});
});

describe('a disabled mod whose own name differs from its Forge name', () => {
	const entry = catalogEntry({ mod: catalogMod({ id: 47, name: 'Forge Name' }) });
	const mod = modInfo({ name: 'own-name', forge_id: '47', state: 'disabled' });

	function row(name: string): HTMLElement {
		const found = screen.getByRole('checkbox', { name: `Select ${name}` }).closest('[role="row"]');
		if (!(found instanceof HTMLElement)) {
			throw new Error(`no row for ${name}`);
		}
		return found;
	}

	it('shows as disabled and is enabled by its own name', async () => {
		const user = userEvent.setup();
		stubView({ catalog: [alpha, entry], mods: [mod] });
		rpc.returns('enable_mod', { name: 'own-name', state: 'enabled' });
		mount();

		await screen.findByLabelText('Select Forge Name');
		expect(within(row('Forge Name')).getByText('Disabled')).toBeInTheDocument();
		expect(within(row('Alpha')).getByText('Not installed')).toBeInTheDocument();
		await user.click(within(row('Forge Name')).getAllByRole('button', { name: 'Enable' })[0]);

		expect(rpc.payloads('enable_mod')).toEqual([{ path: GAME_DIR, name: 'own-name' }]);
	});

	it('is removed by its own name', async () => {
		const user = userEvent.setup();
		stubView({ catalog: [entry], mods: [mod] });
		rpc.returns('plan_profile_cleanup', { removals: [], untouched: [] });
		rpc.returns('remove_mod', { name: 'own-name' });
		mount();

		await screen.findByLabelText('Select Forge Name');
		await user.click(within(row('Forge Name')).getByRole('button', { name: 'Remove' }));
		const dialog = await screen.findByRole('dialog', { name: 'Remove Forge Name?' });
		await user.click(within(dialog).getByRole('button', { name: 'Remove' }));

		expect(rpc.payloads('remove_mod')).toEqual([
			{ path: GAME_DIR, name: 'own-name', force: false, clean_profiles: false }
		]);
	});

	it('is enabled by its own name through the selection', async () => {
		const user = userEvent.setup();
		stubView({ catalog: [entry], mods: [mod] });
		rpc.returns('enable_mod', { name: 'own-name', state: 'enabled' });
		mount();

		await user.click(await screen.findByRole('checkbox', { name: 'Select Forge Name' }));
		await user.click(await screen.findByRole('button', { name: 'Enable (1)' }));

		expect(rpc.payloads('enable_mod')).toEqual([{ path: GAME_DIR, name: 'own-name' }]);
	});

	it.each(['Installed', 'Disabled'])('is listed under the %s state filter', async (option) => {
		const user = userEvent.setup();
		stubView({ catalog: [alpha, entry], mods: [mod] });
		mount();

		await screen.findByLabelText('Select Alpha');
		await user.click(screen.getByRole('button', { name: 'Add filter' }));
		await user.click(await screen.findByRole('button', { name: 'State' }));
		const popover = await screen.findByRole('dialog', { name: 'Filter by State' });
		await user.click(within(popover).getByRole('radio', { name: new RegExp(`^${option}`) }));
		await user.click(within(popover).getByRole('button', { name: 'Apply' }));

		await vi.waitFor(() => {
			expect(screen.queryByLabelText('Select Alpha')).toBeNull();
		});
		expect(screen.queryByLabelText('Select Forge Name')).toBeInTheDocument();
	});

	it('is no "Update all" target even when a newer version is out', async () => {
		const outdated = { ...entry, state: 'update_available' as const, installed_version: '1.0.0' };
		stubView({ catalog: [outdated], mods: [mod] });
		const recorded = mount();

		await screen.findByLabelText('Select Forge Name');

		expect(recorded.updatable.at(-1)).toEqual([]);
	});
});

describe('a disabled mod that shares its name with a catalog row', () => {
	it('leaves that row alone when its Forge id has a row of its own', async () => {
		stubView({
			catalog: [alpha, catalogEntry({ mod: catalogMod({ id: 99, name: 'Renamed' }) })],
			mods: [modInfo({ name: 'alpha', forge_id: '99', state: 'disabled' })]
		});
		mount();

		await screen.findByLabelText('Select Alpha');

		const [, alphaRow, renamedRow] = screen.getAllByRole('row');
		expect(within(alphaRow).getByText('Not installed')).toBeInTheDocument();
		expect(within(alphaRow).getByRole('button', { name: 'Install' })).toBeInTheDocument();
		expect(within(renamedRow).getByText('Disabled')).toBeInTheDocument();
	});

	it.each([
		{ id: 'it carries no Forge id', forgeId: '' },
		{ id: 'no row carries its Forge id', forgeId: '99' }
	])('shows that row as disabled and offers Enable when $id', async ({ forgeId }) => {
		const user = userEvent.setup();
		stubView({
			catalog: [alpha],
			mods: [modInfo({ name: 'alpha', forge_id: forgeId, state: 'disabled' })]
		});
		rpc.returns('enable_mod', { name: 'alpha', state: 'enabled' });
		mount();

		await screen.findByLabelText('Select Alpha');
		const [, alphaRow] = screen.getAllByRole('row');
		expect(within(alphaRow).getByText('Disabled')).toBeInTheDocument();
		await user.click(within(alphaRow).getAllByRole('button', { name: 'Enable' })[0]);

		expect(rpc.payloads('enable_mod')).toEqual([{ path: GAME_DIR, name: 'alpha' }]);
	});
});

describe('quick tabs', () => {
	it('narrows the rows to the installed mods and marks the tab as the current one', async () => {
		const user = userEvent.setup();
		stubView();
		mount();

		await screen.findByLabelText('Select Alpha');
		await user.click(within(quickTabs()).getByRole('button', { name: 'Installed' }));

		expect(await screen.findByText('1 result')).toBeInTheDocument();
		expect(rowNames()).toEqual(['Beta']);
		expect(within(quickTabs()).getByRole('button', { name: 'Installed' })).toHaveAttribute(
			'aria-current',
			'page'
		);
	});

	it('narrows the rows to the favorites the backend reported', async () => {
		const user = userEvent.setup();
		stubView({ favorites: [1] });
		mount();

		await screen.findByLabelText('Select Alpha');
		await user.click(screen.getByRole('button', { name: 'Favorites' }));

		expect(await screen.findByText('1 result')).toBeInTheDocument();
		expect(rowNames()).toEqual(['Alpha']);
	});

	it('narrows the rows to the mods a newer version is out for', async () => {
		const user = userEvent.setup();
		const outdated = catalogEntry({
			mod: catalogMod({ id: 3, name: 'Gamma' }),
			state: 'update_available',
			installed_version: '1.0.0',
			latest_version: catalogVersion({ version: '2.0.0' })
		});
		stubView({
			catalog: [alpha, beta, outdated],
			mods: [modInfo({ name: 'gamma-trailer', forge_id: '3', state: 'installed' })]
		});
		mount();

		await screen.findByLabelText('Select Alpha');
		await user.click(within(quickTabs()).getByRole('button', { name: 'Updates' }));

		expect(await screen.findByText('1 result')).toBeInTheDocument();
		expect(rowNames()).toEqual(['Gamma']);
		expect(within(quickTabs()).getByRole('button', { name: 'Updates' })).toHaveAttribute(
			'aria-current',
			'page'
		);
	});

	it('leaves no row when nothing was seen inside the new-mods window', async () => {
		const user = userEvent.setup();
		stubView();
		mount();

		await screen.findByLabelText('Select Alpha');
		await user.click(screen.getByRole('button', { name: 'New' }));

		expect(await screen.findByText('0 results')).toBeInTheDocument();
	});

	it('keeps the mods the catalog first saw inside the new-mods window', async () => {
		const user = userEvent.setup();
		const fresh = catalogEntry({
			mod: catalogMod({
				id: 4,
				name: 'Fresh',
				first_seen_at: new Date(Date.now() - 86_400_000).toISOString()
			})
		});
		stubView({ catalog: [alpha, fresh] });
		mount();

		await screen.findByLabelText('Select Fresh');
		await user.click(screen.getByRole('button', { name: 'New' }));

		expect(await screen.findByText('1 result')).toBeInTheDocument();
		expect(rowNames()).toEqual(['Fresh']);
	});

	it('goes back to every row when All is picked again', async () => {
		const user = userEvent.setup();
		stubView();
		mount();

		await screen.findByLabelText('Select Alpha');
		await user.click(within(quickTabs()).getByRole('button', { name: 'Installed' }));
		await screen.findByText('1 result');
		await user.click(within(quickTabs()).getByRole('button', { name: 'All' }));

		expect(await screen.findByText('2 results')).toBeInTheDocument();
	});
});

describe('the filter bar', () => {
	it('offers the SPT version of the game directory as the compatibility value', async () => {
		stubView();
		mount();

		expect(await screen.findByRole('button', { name: 'SPT 4.1.0' })).toBeInTheDocument();
	});

	it('adds a category pill and narrows the rows to that category', async () => {
		const user = userEvent.setup();
		stubView();
		mount();

		await screen.findByLabelText('Select Alpha');
		await user.click(screen.getByRole('button', { name: 'Add filter' }));
		await user.click(await screen.findByRole('button', { name: 'Category' }));

		const popover = await screen.findByRole('dialog', { name: 'Filter by Category' });
		await user.click(within(popover).getByRole('radio', { name: 'Weapons' }));
		await user.click(within(popover).getByRole('button', { name: 'Apply' }));

		expect(await screen.findByText('1 result')).toBeInTheDocument();
		expect(rowNames()).toEqual(['Beta']);
	});

	it('removes the compatibility pill and lets incompatible mods back in', async () => {
		const user = userEvent.setup();
		stubView({
			catalog: [alpha, catalogEntry({ mod: catalogMod({ id: 9, name: 'Old' }), latest_version: null })]
		});
		mount();

		await screen.findByLabelText('Select Alpha');
		await user.click(screen.getByRole('button', { name: 'Remove Compatibility filter' }));

		expect(await screen.findByText('2 results')).toBeInTheDocument();
		expect(rowNames()).toEqual(['Alpha', 'Old']);
	});

	it('restores the default filter when the filters are cleared', async () => {
		const user = userEvent.setup();
		stubView();
		mount();

		await screen.findByLabelText('Select Alpha');
		await user.click(screen.getByRole('button', { name: 'Remove Compatibility filter' }));
		await screen.findByText('2 results');

		await user.click(screen.getByRole('button', { name: 'Clear filters' }));

		expect(await screen.findByRole('button', { name: 'SPT 4.1.0' })).toBeInTheDocument();
	});
});

describe('sorting', () => {
	it('sorts by name ascending, then descending, then back to the catalog order', async () => {
		const user = userEvent.setup();
		stubView({ catalog: [beta, alpha] });
		mount();

		await screen.findByLabelText('Select Alpha');
		expect(rowNames()).toEqual(['Beta', 'Alpha']);

		await user.click(screen.getByRole('button', { name: 'Mod' }));
		expect(rowNames()).toEqual(['Alpha', 'Beta']);

		await user.click(screen.getByRole('button', { name: 'Mod ▲' }));
		expect(rowNames()).toEqual(['Beta', 'Alpha']);

		await user.click(screen.getByRole('button', { name: 'Mod ▼' }));
		expect(rowNames()).toEqual(['Beta', 'Alpha']);
		expect(screen.getByRole('button', { name: 'Mod' })).toBeInTheDocument();
	});

	it('starts the download column at the biggest number', async () => {
		const user = userEvent.setup();
		stubView({ catalog: [beta, alpha] });
		mount();

		await screen.findByLabelText('Select Alpha');
		await user.click(screen.getByRole('button', { name: 'Downloads' }));

		expect(rowNames()).toEqual(['Beta', 'Alpha']);
		expect(screen.getByRole('button', { name: 'Downloads ▼' })).toBeInTheDocument();
	});
});

describe('saving the current mods as a set', () => {
	it('stores the set under the name the player typed and confirms it', async () => {
		const user = userEvent.setup();
		stubView();
		rpc.returns('list_mod_sets', { sets: [], bindings: [] });
		rpc.returns('save_mod_set', { name: 'Raid night', created_at: '2026-01-01', entries: [] });
		mount();

		await user.click(await screen.findByRole('button', { name: 'Save current mods as set' }));
		await user.type(screen.getByLabelText('Set name'), 'Raid night');
		await user.click(screen.getByRole('button', { name: 'Save' }));

		expect(rpc.payloads('save_mod_set')).toEqual([
			{ path: GAME_DIR, name: 'Raid night', entries: null }
		]);
		expect(
			await screen.findByText('The mods that are on now are saved as "Raid night".')
		).toBeInTheDocument();
	});

	it('asks before replacing a set that already carries the name', async () => {
		const user = userEvent.setup();
		stubView();
		rpc.returns('list_mod_sets', {
			sets: [{ name: 'Raid night', created_at: '2026-01-01', entries: [] }],
			bindings: []
		});
		rpc.returns('save_mod_set', { name: 'Raid night', created_at: '2026-01-02', entries: [] });
		mount();

		await user.click(await screen.findByRole('button', { name: 'Save current mods as set' }));
		await user.type(screen.getByLabelText('Set name'), 'Raid night');
		await user.click(screen.getByRole('button', { name: 'Save' }));

		expect(
			await screen.findByText('A set named "Raid night" already exists. Replace its mods?')
		).toBeInTheDocument();
		expect(rpc.payloads('save_mod_set')).toEqual([]);

		await user.click(screen.getByRole('button', { name: 'Replace' }));

		expect(rpc.payloads('save_mod_set')).toEqual([
			{ path: GAME_DIR, name: 'Raid night', entries: null }
		]);
	});

	it('shows the failure message when the set cannot be stored', async () => {
		const user = userEvent.setup();
		stubView();
		rpc.returns('list_mod_sets', { sets: [], bindings: [] });
		rpc.rejects('save_mod_set', apiError('That name is not allowed.', 'BAD_NAME'));
		mount();

		await user.click(await screen.findByRole('button', { name: 'Save current mods as set' }));
		await user.type(screen.getByLabelText('Set name'), 'Raid night');
		await user.click(screen.getByRole('button', { name: 'Save' }));

		expect(await screen.findByText('That name is not allowed.')).toBeInTheDocument();
	});
});
