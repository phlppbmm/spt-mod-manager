/**
 * Component tests for what the settings say after a mod set was applied.
 *
 * Setup: the page is mounted with a stored game directory, a stubbed Tauri
 * surface and a canned result of applying the host's set. Assertions read the
 * note below the section. Reason: a set turns mods off by itself, so this note
 * is the only place that tells the player where the presets of those mods are
 * and what the set could not do.
 */

import { render, screen } from '@testing-library/svelte';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';

import { setSubNav } from '$lib/shellstate';
import { invalidate } from '$lib/viewcache';

import Page from '../../src/routes/settings/+page.svelte';
import { modSet, sptReleaseList } from '../support/factories';
import { restorePlan } from '../support/restore';
import { rpc } from '../support/rpc';

vi.mock('$lib/api/transport', async (importOriginal) => {
	const { transportMock } = await import('../support/rpc');
	return transportMock(await importOriginal<typeof import('$lib/api/transport')>());
});

vi.mock('$app/navigation', () => ({ goto: vi.fn(() => Promise.resolve()) }));
vi.mock('$app/state', () => ({
	page: { url: new URL('http://localhost/settings') }
}));
vi.mock('@tauri-apps/plugin-dialog', () => ({ open: vi.fn(), save: vi.fn() }));
vi.mock('@tauri-apps/plugin-fs', () => ({ writeTextFile: vi.fn(() => Promise.resolve()) }));
vi.mock('@tauri-apps/plugin-clipboard-manager', () => ({
	writeText: vi.fn(() => Promise.resolve())
}));
vi.mock('@tauri-apps/api/app', () => ({ getVersion: vi.fn(() => Promise.resolve('1.2.3')) }));
vi.mock('@tauri-apps/plugin-process', () => ({ relaunch: vi.fn(() => Promise.resolve()) }));
vi.mock('@tauri-apps/plugin-updater', () => ({ check: vi.fn(() => Promise.resolve(null)) }));

const GAME_DIR = '/games/SPT';

beforeEach(() => {
	localStorage.setItem('sptmod.game_dir', GAME_DIR);
});

afterEach(() => {
	rpc.reset();
	invalidate(GAME_DIR);
	setSubNav([], null);
});

it.each([
	{
		id: 'names the files kept with the mods it turned off',
		notices: [],
		kept_files: ['a.json', 'b.json'],
		note: '"Host night": 0 on, 1 off, 0 missing. 2 files you or the game created in the folders of these mods are kept and come back when the mods are on again: a.json, b.json'
	},
	{
		id: 'gives only the outcome when no file was kept',
		notices: [],
		kept_files: [],
		note: '"Host night": 0 on, 1 off, 0 missing.'
	},
	{
		id: 'passes on every notice of the set',
		notices: ['Alpha is already enabled.', '1 file is still kept: c.json'],
		kept_files: [],
		note: '"Host night": 0 on, 1 off, 0 missing. Alpha is already enabled. 1 file is still kept: c.json'
	},
	{
		id: 'names the kept files before the notices',
		notices: ['Alpha is already enabled.'],
		kept_files: ['a.json'],
		note: '"Host night": 0 on, 1 off, 0 missing. 1 file you or the game created in the folders of these mods is kept and comes back when the mods are on again: a.json Alpha is already enabled.'
	}
])('applying a mod set $id', async ({ notices, kept_files, note }) => {
	const user = userEvent.setup();
	rpc.returns('list_mod_sets', { sets: [], bindings: [] });
	rpc.returns('list_local_sources', []);
	rpc.returns('get_fika_settings', { role: 'none', host_address: '', base_url: '' });
	rpc.returns('list_spt_releases', sptReleaseList());
	rpc.returns('plan_spt_undo', {
		available: false,
		from_version: '',
		to_version: '',
		date: null,
		reason: ''
	});
	rpc.returns('plan_restore_setup', restorePlan());
	rpc.returns('import_mod_set', modSet({ name: 'Host night' }));
	rpc.returns('apply_mod_set', {
		name: 'Host night',
		enabled: [],
		disabled: ['Beta'],
		missing: [],
		notices,
		kept_files,
		operation_id: 'op'
	});
	render(Page);

	await user.type(await screen.findByLabelText('Host mod set share code'), 'sptmod:host');
	await user.click(screen.getByRole('button', { name: "Use the host's mods" }));

	expect(await screen.findByText(note)).toBeInTheDocument();
});
