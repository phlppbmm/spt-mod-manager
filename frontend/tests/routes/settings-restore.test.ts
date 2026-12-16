/**
 * Component tests for going back to the state at setup, in the settings.
 *
 * Setup: the page is mounted with a stored game directory, a stubbed Tauri
 * surface and a canned plan of what the return would change. Assertions read
 * the button, the dialog and the payloads the real `$lib/api/client` produced.
 * Reason: the return takes mods and progress away, so the player has to see
 * what goes before anything is sent, and a folder without a recorded setup
 * state must say so instead of offering a button that fails.
 */

import { render, screen, within } from '@testing-library/svelte';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { setSubNav } from '$lib/shellstate';
import { invalidate } from '$lib/viewcache';

import Page from '../../src/routes/settings/+page.svelte';
import { apiError } from '../support/errors';
import { sptReleaseList } from '../support/factories';
import { restorePlan, restoreResult, type RestorePlan } from '../support/restore';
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

const BUSY_MONTHS = restorePlan({
	mods_removed: ['Newcomer'],
	mods_restored: ['Old Trader'],
	profiles: ['SPT_Runtime/user/profiles/abc.json']
});

function mount(plan: RestorePlan): void {
	rpc.returns('list_mod_sets', { sets: [], bindings: [] });
	rpc.returns('list_local_sources', []);
	rpc.returns('get_fika_settings', { role: 'none', host_address: '', base_url: '' });
	rpc.returns('list_spt_releases', sptReleaseList());
	rpc.returns('plan_spt_undo', {
		available: true,
		from_version: '4.1.0',
		to_version: '4.0.1',
		date: null,
		reason: ''
	});
	rpc.returns('plan_restore_setup', plan);
	rpc.returns('restore_setup', restoreResult());
	render(Page);
}

function restoreButton(): Promise<HTMLElement> {
	return screen.findByRole('button', { name: /state at setup/i });
}

/** The button of the dialog that goes ahead, whatever it is called. */
function goAhead(dialog: HTMLElement): HTMLElement {
	const [button] = within(dialog)
		.getAllByRole('button')
		.filter((candidate) => !/^(close|cancel)$/i.test(candidate.textContent?.trim() ?? ''));
	return button;
}

async function openDialog(user: ReturnType<typeof userEvent.setup>): Promise<HTMLElement> {
	const button = await restoreButton();
	await vi.waitFor(() => {
		expect(button).toBeEnabled();
	});
	await user.click(button);
	return screen.findByRole('dialog');
}

beforeEach(() => {
	localStorage.setItem('sptmod.game_dir', GAME_DIR);
});

afterEach(() => {
	rpc.reset();
	invalidate(GAME_DIR);
	setSubNav([], null);
});

describe('going back to the state at setup', () => {
	it('names the mods that go, the mods that come back and the profiles first', async () => {
		const user = userEvent.setup();
		mount(BUSY_MONTHS);

		const dialog = await openDialog(user);

		await vi.waitFor(() => {
			expect(dialog).toHaveTextContent('Newcomer');
		});
		expect(dialog).toHaveTextContent('Old Trader');
		expect(dialog).toHaveTextContent('abc');
		expect(dialog).toHaveTextContent(/backup|copy|copies/i);
		expect(rpc.payloads('restore_setup')).toEqual([]);
	});

	it('goes back once the player confirmed', async () => {
		const user = userEvent.setup();
		mount(BUSY_MONTHS);

		await user.click(goAhead(await openDialog(user)));

		await vi.waitFor(() => {
			expect(rpc.payloads('restore_setup')).toEqual([{ path: GAME_DIR }]);
		});
	});

	it('changes nothing when the dialog is closed', async () => {
		const user = userEvent.setup();
		mount(BUSY_MONTHS);

		const dialog = await openDialog(user);
		await user.click(within(dialog).getByRole('button', { name: /^(close|cancel)$/i }));

		expect(screen.queryByRole('dialog')).toBeNull();
		expect(rpc.payloads('restore_setup')).toEqual([]);
	});

	it('shows why the return was refused', async () => {
		const user = userEvent.setup();
		mount(BUSY_MONTHS);
		rpc.rejects('restore_setup', apiError('Close the game first.', 'GAME_RUNNING'));

		await user.click(goAhead(await openDialog(user)));

		expect(await screen.findByText(/Close the game first\./)).toBeInTheDocument();
	});

	it('says when the folder is back as it was at setup', async () => {
		const user = userEvent.setup();
		mount(BUSY_MONTHS);

		await user.click(goAhead(await openDialog(user)));

		expect(
			await screen.findByText('The game folder is as it was at setup.')
		).toBeInTheDocument();
		expect(screen.queryByRole('dialog')).toBeNull();
	});

	it('asks for nothing while it cannot tell what would change', async () => {
		const user = userEvent.setup();
		mount(BUSY_MONTHS);
		const button = await restoreButton();
		rpc.rejects('plan_restore_setup', apiError('The folder cannot be read.', 'INTERNAL_ERROR'));

		await user.click(button);

		expect(await screen.findByText('The folder cannot be read.')).toBeInTheDocument();
		expect(screen.queryByRole('dialog')).toBeNull();
		expect(rpc.payloads('restore_setup')).toEqual([]);
	});

	it('tells the profiles that go from the profiles that change', async () => {
		const user = userEvent.setup();
		mount(
			restorePlan({
				mods_restored: ['Edited Mod'],
				profiles: ['SPT_Runtime/user/profiles/changed-one.json'],
				profiles_removed: ['SPT_Runtime/user/profiles/new-one.json']
			})
		);

		const dialog = await openDialog(user);

		const listWith = (name: string): Element | null =>
			within(dialog).getByText(new RegExp(name)).closest('ul');
		expect(listWith('new-one')).not.toBeNull();
		expect(listWith('changed-one')).not.toBeNull();
		expect(listWith('new-one')).not.toBe(listWith('changed-one'));
		expect(dialog).toHaveTextContent('Edited Mod');
	});

	it('promises nothing where the return is not available', async () => {
		const reason = 'This folder was set up by an older version.';
		mount(restorePlan({ available: false, reason, date: null }));

		expect(await screen.findByText(new RegExp(reason))).toBeInTheDocument();
		expect(screen.queryByText(/you can go back/i)).toBeNull();
		expect(screen.queryByText(/recorded this folder/i)).toBeNull();
	});

	it('promises the return where it is available', async () => {
		mount(BUSY_MONTHS);

		expect(await screen.findByText(/you can go back/i)).toBeInTheDocument();
	});

	it('leaves the page usable while the plan is being looked up', async () => {
		const user = userEvent.setup();
		mount(BUSY_MONTHS);
		const button = await restoreButton();
		await vi.waitFor(() => {
			expect(button).toBeEnabled();
		});
		let answer: (plan: RestorePlan) => void = () => undefined;
		rpc.handle(
			'plan_restore_setup',
			() => new Promise<RestorePlan>((resolve) => (answer = resolve))
		);

		await user.click(button);

		expect(screen.getByRole('button', { name: 'Change path' })).toBeEnabled();
		expect(screen.getByRole('button', { name: 'Undo the last SPT change' })).toBeEnabled();
		answer(BUSY_MONTHS);
		expect(await screen.findByRole('dialog')).toHaveTextContent('Newcomer');
	});

	it('explains why it is not available and offers nothing to click', async () => {
		const reason = 'This folder was set up by an older version, which did not keep its first state.';
		mount(restorePlan({ available: false, reason, date: null }));

		expect(await screen.findByText(new RegExp(reason))).toBeInTheDocument();
		expect(await restoreButton()).toBeDisabled();
	});
});
