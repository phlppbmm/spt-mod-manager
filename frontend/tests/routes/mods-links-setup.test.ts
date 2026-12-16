/**
 * Component tests for the review of suggested Forge links right after the setup.
 *
 * Setup: the mods page starts without a folder, so it shows the setup; the
 * stand-in backend finds two mods to adopt and suggests a link for one. The
 * first catalog sync waits at a gate. Assertions read whether the review opens.
 * Reason: adopted mods never have a link, and suggestions need the catalog the
 * first sync brings, but a dialog that comes back uninvited is a nuisance.
 *
 * Every test has a folder of its own, because the page syncs each folder once
 * per session.
 */

import { render, screen, waitFor } from '@testing-library/svelte';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { clearFilter } from '$lib/filterstate';
import { requestIntent, takeIntents } from '$lib/intents';
import { setGameDir, setSubNav } from '$lib/shellstate';
import { invalidate } from '$lib/viewcache';

import Page from '../../src/routes/+page.svelte';
import { apiError } from '../support/errors';
import { modInfo } from '../support/factories';
import {
	candidate,
	createGate,
	dialogButton,
	pageReady,
	settle,
	stubLinkBackend,
	suggestion,
	type Gate,
	type LinkBackend
} from '../support/links';
import { rpc } from '../support/rpc';

vi.mock('$lib/api/transport', async (importOriginal) => {
	const { transportMock } = await import('../support/rpc');
	return transportMock(await importOriginal<typeof import('$lib/api/transport')>());
});

vi.mock('@tauri-apps/plugin-dialog', () => ({ open: vi.fn(), save: vi.fn() }));
vi.mock('@tauri-apps/plugin-opener', () => ({ openUrl: vi.fn() }));

type User = ReturnType<typeof userEvent.setup>;

const TRADER = 'SPT_Runtime/user/mods/Trader';
const PLUGIN = 'BepInEx/plugins/Plugin.dll';
const REVIEW = 'Link mods to the Forge';
const NO_CATALOG = 'Sync the catalog to get suggestions.';
const SUGGESTED = [suggestion('Trader', [candidate(47, 'Trader')])];

let folderCount = 0;
let gameDir = '';
let backend: LinkBackend;
let sync: Gate;

function review(): HTMLElement | null {
	return screen.queryByRole('dialog', { name: REVIEW });
}

/** Takes the first step of the setup for `folder`. */
async function enterFolder(user: User, folder: string): Promise<void> {
	const input = await screen.findByLabelText('SPT installation folder');
	await user.clear(input);
	await user.type(input, folder);
	await user.click(screen.getByRole('button', { name: 'Continue' }));
}

/** Adopts every mod that was found but `left`. */
async function setUp(user: User, ...left: string[]): Promise<void> {
	await enterFolder(user, gameDir);
	await screen.findByRole('checkbox', { name: new RegExp(TRADER) });
	for (const path of left) {
		await user.click(screen.getByRole('checkbox', { name: new RegExp(path) }));
	}
	await user.click(screen.getByRole('button', { name: /^Adopt \d+ of \d+/ }));
}

/** Ends the sync while no page is mounted. */
async function endSyncUnseen(): Promise<void> {
	sync.open();
	await settle();
}

async function endSync(): Promise<void> {
	sync.open();
	await pageReady();
}

beforeEach(() => {
	folderCount += 1;
	gameDir = `/games/links-setup-${folderCount}`;
	sync = createGate();
	backend = stubLinkBackend({ suggestions: SUGGESTED });
	const answer = {
		new_mods: 0,
		updated_mods: 0,
		new_versions: 0,
		updated_versions: 0,
		pages: 1,
		full: false,
		operation_id: 'op'
	};
	rpc.handle('sync_catalog', () => sync.opened.then(() => answer));
	rpc.handle('init_game_dir', (payload) => ({
		game_dir: (payload as { path: string }).path,
		commit: 'c0ffee',
		spt_version: '4.1.0',
		warnings: [],
		pre_existing_mods: [TRADER, PLUGIN],
		adopted: [],
		not_adopted: []
	}));
	rpc.returns('adopt_mod', { mod: modInfo(), files: [] });
});

afterEach(async () => {
	sync.open();
	await settle();
	rpc.reset();
	invalidate(gameDir);
	clearFilter();
	setSubNav([], null);
	setGameDir(null);
	takeIntents(['change-folder']);
});

describe('after a setup that adopted mods', () => {
	it('opens the review on its own, and not again once it was closed', async () => {
		const user = userEvent.setup();
		const { unmount } = render(Page);
		await setUp(user);
		await waitFor(() => {
			expect(review()).toBeInTheDocument();
		});

		await user.click(dialogButton('Close'));
		await endSync();
		expect(review()).toBeNull();

		await user.click(screen.getByRole('button', { name: 'Sync catalog' }));
		await pageReady();
		expect(review()).toBeNull();

		unmount();
		render(Page);
		await pageReady();
		expect(review()).toBeNull();
		expect(screen.getByRole('button', { name: 'Review' })).toBeEnabled();
	});

	it.each([
		{ id: 'there was no catalog before', notice: NO_CATALOG },
		{ id: 'the catalog did not name the mod before', notice: '' }
	])('opens it only after the first sync when $id', async ({ notice }) => {
		const user = userEvent.setup();
		backend.suggestions = [];
		backend.notice = notice;
		render(Page);
		await setUp(user);
		await screen.findByRole('button', { name: 'Syncing…' });
		await settle();
		expect(review()).toBeNull();

		backend.suggestions = SUGGESTED;
		backend.notice = '';
		await endSync();

		expect(review()).toBeInTheDocument();
	});

	it('opens it later when another page was open while the sync ended', async () => {
		const user = userEvent.setup();
		backend.suggestions = [];
		backend.notice = NO_CATALOG;
		const { unmount } = render(Page);
		await setUp(user);
		await screen.findByRole('button', { name: 'Syncing…' });
		await settle();
		unmount();
		backend.suggestions = SUGGESTED;
		backend.notice = '';
		await endSyncUnseen();

		render(Page);
		await pageReady();

		expect(review()).toBeInTheDocument();
	});

	it('opens it when only some of the mods could be adopted', async () => {
		const user = userEvent.setup();
		rpc.handle('adopt_mod', (payload) => {
			if ((payload as { target: string }).target === PLUGIN) {
				throw apiError('This file cannot be read.', 'CONFLICT');
			}
			return { mod: modInfo(), files: [] };
		});
		render(Page);
		await setUp(user);
		await screen.findByText(/This file cannot be read\./);
		await user.click(screen.getByRole('button', { name: 'Continue' }));
		await endSync();

		expect(review()).toBeInTheDocument();
	});

	it('does not open it for suggestions that come up long after', async () => {
		const user = userEvent.setup();
		backend.suggestions = [];
		render(Page);
		await setUp(user);
		await screen.findByRole('button', { name: 'Syncing…' });
		await endSync();

		backend.suggestions = SUGGESTED;
		await user.click(screen.getByRole('button', { name: 'Sync catalog' }));

		expect(await screen.findByRole('button', { name: 'Review' })).toBeEnabled();
		await pageReady();
		expect(review()).toBeNull();
	});

	it('does not open it for another folder chosen meanwhile', async () => {
		const user = userEvent.setup();
		backend.suggestions = [];
		backend.notice = NO_CATALOG;
		render(Page);
		await setUp(user);
		await screen.findByRole('button', { name: 'Syncing…' });

		rpc.rejects('init_game_dir', apiError('Already set up.', 'ALREADY_INITIALIZED'));
		backend.suggestions = SUGGESTED;
		backend.notice = '';
		requestIntent({ kind: 'change-folder' });
		await enterFolder(user, `${gameDir}-other`);
		await endSync();

		expect(rpc.payloads('suggest_links')).toContainEqual({ path: `${gameDir}-other` });
		expect(screen.getByRole('button', { name: 'Review' })).toBeEnabled();
		expect(review()).toBeNull();
	});

	it('waits for its own folder when the page comes back with another one', async () => {
		const user = userEvent.setup();
		const other = `${gameDir}-other`;
		backend.suggestions = [];
		backend.notice = NO_CATALOG;
		const { unmount } = render(Page);
		await setUp(user);
		await screen.findByRole('button', { name: 'Syncing…' });
		unmount();
		await endSyncUnseen();
		backend.suggestions = SUGGESTED;
		backend.notice = '';

		localStorage.setItem('sptmod.game_dir', other);
		const { unmount: leaveOther } = render(Page);
		await pageReady();
		expect(rpc.payloads('suggest_links')).toContainEqual({ path: other });
		expect(review()).toBeNull();
		leaveOther();

		localStorage.setItem('sptmod.game_dir', gameDir);
		render(Page);
		await pageReady();
		expect(review()).toBeInTheDocument();
	});
});

describe('without a mod that was adopted', () => {
	it('stays closed when the player left every mod alone', async () => {
		const user = userEvent.setup();
		render(Page);
		await setUp(user, TRADER, PLUGIN);
		await endSync();

		expect(screen.getByRole('button', { name: 'Review' })).toBeEnabled();
		expect(review()).toBeNull();
	});

	it('stays closed when no mod could be adopted', async () => {
		const user = userEvent.setup();
		rpc.rejects('adopt_mod', apiError('This file cannot be read.', 'CONFLICT'));
		render(Page);
		await setUp(user);
		await screen.findAllByText(/This file cannot be read\./);
		await user.click(screen.getByRole('button', { name: 'Continue' }));
		await endSync();

		expect(screen.getByRole('button', { name: 'Review' })).toBeEnabled();
		expect(review()).toBeNull();
	});

	it.each([
		{
			id: 'there is nothing to adopt',
			init: () =>
				rpc.returns('init_game_dir', {
					game_dir: gameDir,
					commit: 'c0ffee',
					spt_version: '4.1.0',
					warnings: [],
					pre_existing_mods: [],
					adopted: [],
					not_adopted: []
				})
		},
		{
			id: 'the folder was set up before',
			init: () =>
				rpc.rejects('init_game_dir', apiError('Already set up.', 'ALREADY_INITIALIZED'))
		}
	])('stays closed when $id', async ({ init }) => {
		const user = userEvent.setup();
		init();
		render(Page);
		await enterFolder(user, gameDir);
		await screen.findByRole('button', { name: 'Syncing…' });
		await endSync();

		expect(screen.getByRole('button', { name: 'Review' })).toBeEnabled();
		expect(review()).toBeNull();
	});
});
