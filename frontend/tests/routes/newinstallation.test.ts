/**
 * Component tests for where creating a new SPT installation can be reached.
 *
 * Setup: the setup card and the settings page are mounted with a stubbed Tauri
 * surface and a creation that ends when the test says so. Assertions read the
 * rendered screens, the stored game folder and the navigation. Reason: a player
 * without any SPT and one who has it already start from different screens, and
 * both have to find the same single run again.
 */

import { render, screen } from '@testing-library/svelte';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { goto } from '$app/navigation';

import { dismissCreation, startCreation } from '$lib/newinstallation';
import { setSubNav } from '$lib/shellstate';
import { invalidate } from '$lib/viewcache';

import SetupScreen from '$lib/components/SetupScreen.svelte';
import SettingsPage from '../../src/routes/settings/+page.svelte';
import { sptReleaseList } from '../support/factories';
import { restorePlan } from '../support/restore';
import { rpc } from '../support/rpc';

vi.mock('$lib/api/transport', async (importOriginal) => {
	const { transportMock } = await import('../support/rpc');
	return transportMock(await importOriginal<typeof import('$lib/api/transport')>());
});

vi.mock('$app/navigation', () => ({ goto: vi.fn(() => Promise.resolve()) }));
vi.mock('$app/state', () => ({ page: { url: new URL('http://localhost/settings') } }));
vi.mock('@tauri-apps/plugin-dialog', () => ({ open: vi.fn(), save: vi.fn() }));
vi.mock('@tauri-apps/plugin-opener', () => ({ openUrl: vi.fn(() => Promise.resolve()) }));
vi.mock('@tauri-apps/plugin-fs', () => ({ writeTextFile: vi.fn(() => Promise.resolve()) }));
vi.mock('@tauri-apps/plugin-clipboard-manager', () => ({
	writeText: vi.fn(() => Promise.resolve())
}));
vi.mock('@tauri-apps/api/app', () => ({ getVersion: vi.fn(() => Promise.resolve('1.2.3')) }));
vi.mock('@tauri-apps/plugin-process', () => ({ relaunch: vi.fn(() => Promise.resolve()) }));
vi.mock('@tauri-apps/plugin-updater', () => ({ check: vi.fn(() => Promise.resolve(null)) }));

const OLD_DIR = '/games/SPT';
const CREATE = { name: 'Create a new SPT installation…' };

/** Starts a creation from nowhere, and returns what lets it finish. */
function running(): () => void {
	let finish: (result: unknown) => void = () => {};
	rpc.handle(
		'create_new_installation',
		() => new Promise((resolve) => (finish = resolve))
	);
	void startCreation({ source: '/live', target: '/new', sptVersion: '5.0.0' }, [
		{ name: 'copy', title: 'Copy your game', size: 0 }
	]);
	return () =>
		finish({
			game_dir: '/new',
			spt_version: '5.0.0',
			client_build: 48982,
			warnings: [],
			operation_id: 'op'
		});
}

beforeEach(() => {
	rpc.returns('find_live_clients', []);
	rpc.returns('list_installable_releases', [
		{ spt_version: '5.0.0', client_build: 48982, download_size: null }
	]);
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
});

afterEach(() => {
	dismissCreation();
	rpc.reset();
	invalidate(OLD_DIR);
	setSubNav([], null);
	vi.mocked(goto).mockClear();
});

describe('from the setup screen', () => {
	it('opens without a game folder, and goes back to choosing one', async () => {
		const user = userEvent.setup();
		render(SetupScreen, { props: { initialPath: '', onready: () => {} } });

		await user.click(screen.getByRole('button', CREATE));
		expect(await screen.findByText(/No Escape from Tarkov was found/)).toBeInTheDocument();
		expect(screen.queryByLabelText('SPT installation folder')).not.toBeInTheDocument();

		await user.click(screen.getByRole('button', { name: 'Back' }));

		expect(screen.getByLabelText('SPT installation folder')).toBeInTheDocument();
	});

	it('shows a run started elsewhere and hands the finished folder on', async () => {
		const user = userEvent.setup();
		const finish = running();
		const ready: [string, boolean][] = [];
		render(SetupScreen, {
			props: {
				initialPath: '',
				onready: (path: string, adopted: boolean) => ready.push([path, adopted])
			}
		});
		expect(screen.getByRole('progressbar')).toBeInTheDocument();
		await vi.waitFor(() => expect(rpc.names()).toContain('create_new_installation'));

		finish();
		await user.click(await screen.findByRole('button', { name: 'Open the new installation' }));

		expect(ready).toEqual([['/new', false]]);
	});
});

describe('from the settings', () => {
	it.each([
		{ id: 'with a game folder', stored: OLD_DIR },
		{ id: 'without a game folder', stored: null }
	])('is offered $id, and keeps the stored folder when left', async ({ stored }) => {
		const user = userEvent.setup();
		if (stored !== null) {
			localStorage.setItem('sptmod.game_dir', stored);
		}
		render(SettingsPage);
		expect(screen.getByText(/neither replaced nor changed/)).toBeInTheDocument();

		await user.click(screen.getByRole('button', CREATE));
		await screen.findByText(/No Escape from Tarkov was found/);
		await user.click(screen.getByRole('button', { name: 'Back' }));

		expect(screen.getByRole('button', CREATE)).toBeInTheDocument();
		expect(localStorage.getItem('sptmod.game_dir')).toBe(stored);
	});

	it('switches to the new installation only when the player opens it', async () => {
		const user = userEvent.setup();
		localStorage.setItem('sptmod.game_dir', OLD_DIR);
		const finish = running();
		render(SettingsPage);
		await vi.waitFor(() => expect(rpc.names()).toContain('create_new_installation'));
		finish();
		const button = await screen.findByRole('button', { name: 'Open the new installation' });
		expect(localStorage.getItem('sptmod.game_dir')).toBe(OLD_DIR);

		await user.click(button);

		expect(localStorage.getItem('sptmod.game_dir')).toBe('/new');
		expect(vi.mocked(goto).mock.calls).toEqual([['/']]);
	});
});
