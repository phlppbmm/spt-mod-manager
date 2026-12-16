/**
 * Component tests for the mods in the folder that sptmod does not manage yet.
 *
 * Setup: the mods page is mounted against a stand-in backend whose status
 * names two mods somebody put there by hand; `adopt_mod` moves one of them to
 * the installed mods. Assertions read the page and what the backend was asked.
 * Reason: a player who declined adoption during setup has no other way to
 * adopt later, and the list has to follow what the backend then reports.
 */

import { render, screen } from '@testing-library/svelte';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { clearFilter } from '$lib/filterstate';
import { setGameDir, setSubNav } from '$lib/shellstate';
import { invalidate } from '$lib/viewcache';

import Page from '../../src/routes/+page.svelte';
import { apiError } from '../support/errors';
import { launchStatus, modInfo } from '../support/factories';
import { rpc } from '../support/rpc';

vi.mock('$lib/api/transport', async (importOriginal) => {
	const { transportMock } = await import('../support/rpc');
	return transportMock(await importOriginal<typeof import('$lib/api/transport')>());
});

vi.mock('@tauri-apps/plugin-dialog', () => ({ open: vi.fn(), save: vi.fn() }));
vi.mock('@tauri-apps/plugin-opener', () => ({ openUrl: vi.fn(() => Promise.resolve()) }));

const GAME_DIR = '/games/SPT';
const TRADER = 'SPT_Runtime/user/mods/Trader';
const PLUGIN = 'BepInEx/plugins/Plugin.dll';
// The part of each path an entry has to show, however it words the rest.
const TRADER_NAME = /Trader/;
const PLUGIN_NAME = /Plugin\.dll/;
const REASON = 'This file cannot be read.';

/** Mounts the page; the returned list holds what is still unmanaged. */
function mount(...paths: string[]): string[] {
	const unmanaged = [...paths];
	const adopted: string[] = [];
	rpc.handle('status', () => ({
		spt_version: '4.1.0',
		modified_profiles: [],
		modified_configs: [],
		modified_mod_settings: [],
		manual_mods: unmanaged.map((path) => ({ path, files: [`${path}/file`] })),
		game_files_changed: [],
		other_modified: [],
		other_untracked: []
	}));
	rpc.handle('adopt_mod', (payload) => {
		const { target } = payload as { target: string };
		unmanaged.splice(unmanaged.indexOf(target), 1);
		adopted.push(target);
		return { mod: modInfo({ name: target }), files: [] };
	});
	rpc.handle('list_mods', () => adopted.map((name) => modInfo({ name, forge_id: '' })));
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
	rpc.returns('browse_catalog', []);
	rpc.returns('list_favorites', { mod_ids: [] });
	render(Page);
	return unmanaged;
}

function adoptButtons(): HTMLElement[] {
	return screen.queryAllByRole('button', { name: /^Adopt\b/ });
}

/** The entry a button stands in: the innermost element around it naming a mod. */
function entryOf(button: HTMLElement): string {
	let element: HTMLElement | null = button;
	while (element !== null) {
		const text = element.textContent ?? '';
		if (TRADER_NAME.test(text) || PLUGIN_NAME.test(text)) {
			return text;
		}
		element = element.parentElement;
	}
	return '';
}

function adoptButtonOf(name: RegExp): HTMLElement {
	const button = adoptButtons().find((candidate) => name.test(entryOf(candidate)));
	if (button === undefined) {
		throw new Error(`no Adopt button for ${name.source}`);
	}
	return button;
}

beforeEach(() => {
	localStorage.setItem('sptmod.game_dir', GAME_DIR);
});

afterEach(() => {
	rpc.reset();
	invalidate(GAME_DIR);
	clearFilter();
	setSubNav([], null);
	setGameDir(null);
});

describe('mods that are in the folder but not managed', () => {
	it('are listed with an action to adopt each', async () => {
		mount(TRADER, PLUGIN);

		expect(await screen.findAllByText(TRADER_NAME)).not.toEqual([]);
		expect(screen.queryAllByText(PLUGIN_NAME)).not.toEqual([]);
		expect(adoptButtons()).toHaveLength(2);
	});

	it('are adopted on request, leave the list and join the installed mods', async () => {
		const user = userEvent.setup();
		const unmanaged = mount(TRADER, PLUGIN);

		await screen.findAllByText(TRADER_NAME);
		const readsBefore = rpc.payloads('list_mods').length;
		await user.click(adoptButtonOf(TRADER_NAME));

		await vi.waitFor(() => {
			expect(adoptButtons()).toHaveLength(1);
		});
		expect(rpc.payloads('adopt_mod')).toMatchObject([{ path: GAME_DIR, target: TRADER }]);
		expect(unmanaged).toEqual([PLUGIN]);
		expect(screen.queryAllByText(PLUGIN_NAME)).not.toEqual([]);
		await vi.waitFor(() => {
			expect(rpc.payloads('list_mods').length).toBeGreaterThan(readsBefore);
		});
	});

	it('stay listed with the reason when they cannot be adopted', async () => {
		const user = userEvent.setup();
		mount(TRADER);
		rpc.rejects('adopt_mod', apiError(REASON, 'CONFLICT'));

		await screen.findAllByText(TRADER_NAME);
		await user.click(adoptButtonOf(TRADER_NAME));

		expect(await screen.findByText(new RegExp(REASON))).toBeInTheDocument();
		expect(screen.queryAllByText(TRADER_NAME)).not.toEqual([]);
		expect(adoptButtons()).toHaveLength(1);
	});

	it('take no room when there are none', async () => {
		mount();

		await screen.findByRole('heading', { name: 'Mods' });
		await vi.waitFor(() => {
			expect(rpc.payloads('list_mods').length).toBeGreaterThan(0);
		});
		expect(adoptButtons()).toEqual([]);
	});
});
