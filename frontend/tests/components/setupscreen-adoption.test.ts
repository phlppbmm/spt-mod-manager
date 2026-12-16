/**
 * Component tests for adopting the mods a folder already holds during setup.
 *
 * Setup: `SetupScreen` is mounted against a stand-in backend that behaves like
 * the real one: the folder is set up by the first `init_game_dir`, every later
 * one is refused, and `adopt_mod` takes one mod at a time. Assertions read
 * which mods that backend holds in the end, what the card says and whether the
 * player gets through. Reason: with canned answers alone the second step
 * looked fine while it failed for every player who had mods.
 */

import { render, screen } from '@testing-library/svelte';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import SetupScreen from '$lib/components/SetupScreen.svelte';
import { apiError } from '../support/errors';
import { modInfo } from '../support/factories';
import { rpc } from '../support/rpc';

vi.mock('$lib/api/transport', async (importOriginal) => {
	const { transportMock } = await import('../support/rpc');
	return transportMock(await importOriginal<typeof import('$lib/api/transport')>());
});

vi.mock('@tauri-apps/plugin-dialog', () => ({ open: vi.fn(), save: vi.fn() }));
vi.mock('@tauri-apps/plugin-opener', () => ({ openUrl: vi.fn(() => Promise.resolve()) }));

const GAME_DIR = '/games/SPT';
const TRADER = 'SPT_Runtime/user/mods/Trader';
const DEV_COPY = 'SPT_Runtime/user/mods/DevCopy';
const PLUGIN = 'BepInEx/plugins/Plugin.dll';
const REASON = 'This folder is a developer copy and cannot be managed.';

/** What the stand-in backend holds, and the folders the card handed on. */
interface Setup {
	adopted: string[];
	ready: string[];
}

function mount(refused: Record<string, string> = {}): Setup {
	const setup: Setup = { adopted: [], ready: [] };
	let isSetUp = false;
	rpc.handle('init_game_dir', () => {
		if (isSetUp) {
			throw apiError('This folder is already set up.', 'ALREADY_INITIALIZED');
		}
		isSetUp = true;
		return {
			game_dir: GAME_DIR,
			commit: '0123456789abcdef',
			spt_version: '4.1.0',
			warnings: [],
			pre_existing_mods: [TRADER, DEV_COPY, PLUGIN],
			adopted: [],
			not_adopted: []
		};
	});
	rpc.handle('adopt_mod', (payload) => {
		const { path, target } = payload as { path: string; target: string };
		if (!isSetUp || path !== GAME_DIR) {
			throw apiError('This folder is not set up.', 'GIT_ERROR');
		}
		if (target in refused) {
			throw apiError(refused[target], 'CONFLICT');
		}
		setup.adopted.push(target);
		return { mod: modInfo({ name: target }), files: [] };
	});
	render(SetupScreen, {
		props: { initialPath: GAME_DIR, onready: (path: string) => setup.ready.push(path) }
	});
	return setup;
}

/** Takes the first step and waits for the list of the mods that were found. */
async function reachTheList(user: ReturnType<typeof userEvent.setup>): Promise<void> {
	await user.click(screen.getByRole('button', { name: 'Continue' }));
	await screen.findByRole('checkbox', { name: new RegExp(`${TRADER}`) });
}

async function untick(user: ReturnType<typeof userEvent.setup>, path: string): Promise<void> {
	await user.click(screen.getByRole('checkbox', { name: new RegExp(path) }));
}

async function confirm(user: ReturnType<typeof userEvent.setup>): Promise<void> {
	await user.click(screen.getByRole('button', { name: /^Adopt \d+ of \d+/ }));
}

beforeEach(() => {
	rpc.reset();
});

afterEach(() => {
	rpc.reset();
});

describe('adopting the mods that were found', () => {
	it('ends with every ticked mod adopted and lets the player in', async () => {
		const user = userEvent.setup();
		const setup = mount();

		await reachTheList(user);
		await confirm(user);

		await vi.waitFor(() => {
			expect(setup.ready).toEqual([GAME_DIR]);
		});
		expect(setup.adopted.sort()).toEqual([PLUGIN, DEV_COPY, TRADER].sort());
	});

	it('leaves the mods alone that were unticked', async () => {
		const user = userEvent.setup();
		const setup = mount();

		await reachTheList(user);
		await untick(user, DEV_COPY);
		await confirm(user);

		await vi.waitFor(() => {
			expect(setup.ready).toEqual([GAME_DIR]);
		});
		expect(setup.adopted.sort()).toEqual([PLUGIN, TRADER].sort());
	});

	it('finishes cleanly when the player adopts nothing', async () => {
		const user = userEvent.setup();
		const setup = mount();

		await reachTheList(user);
		for (const path of [TRADER, DEV_COPY, PLUGIN]) {
			await untick(user, path);
		}
		await confirm(user);

		await vi.waitFor(() => {
			expect(setup.ready).toEqual([GAME_DIR]);
		});
		expect(setup.adopted).toEqual([]);
		expect(screen.queryByText('This folder is already set up.')).toBeNull();
	});
});

describe('a mod that cannot be adopted', () => {
	it('is named with its reason, after the others were adopted', async () => {
		const user = userEvent.setup();
		const setup = mount({ [DEV_COPY]: REASON });

		await reachTheList(user);
		await confirm(user);

		const reason = await screen.findByText(new RegExp(REASON));
		expect(reason.closest('li, p, section')?.textContent).toContain('DevCopy');
		expect(setup.adopted.sort()).toEqual([PLUGIN, TRADER].sort());
		// Going on by itself would hide the reason before it can be read.
		expect(setup.ready).toEqual([]);
	});

	it('does not stop the player from going on', async () => {
		const user = userEvent.setup();
		const setup = mount({ [TRADER]: REASON, [DEV_COPY]: REASON, [PLUGIN]: REASON });

		await reachTheList(user);
		await confirm(user);
		await screen.findAllByText(new RegExp(REASON));
		await user.click(screen.getByRole('button', { name: /continue/i }));

		await vi.waitFor(() => {
			expect(setup.ready).toEqual([GAME_DIR]);
		});
	});
});

describe('what the card promises', () => {
	it('says that the current state can be returned to and nothing earlier', async () => {
		const user = userEvent.setup();
		mount();
		const card = screen.getByRole('heading', { name: 'Set up sptmod' }).closest('section');

		const first = card?.textContent ?? '';
		await reachTheList(user);
		const shown = `${first} ${card?.textContent ?? ''}`;

		expect(shown).toMatch(/(go back|return|restore)/i);
		expect(shown).toMatch(/(nothing|not|no)\b[^.]*\bearlier/i);
	});
});

describe('what setup could not manage', () => {
	const WARNING = 'Both runtime folders exist; the newer one is used.';

	function mountWith(found: string[]): string[] {
		const ready: string[] = [];
		rpc.returns('init_game_dir', {
			game_dir: GAME_DIR,
			commit: '0123456789abcdef',
			spt_version: '4.1.0',
			warnings: [WARNING],
			pre_existing_mods: found,
			adopted: [],
			not_adopted: [{ path: DEV_COPY, reason: REASON }]
		});
		rpc.returns('adopt_mod', { mod: modInfo({ name: 'Trader' }), files: [] });
		render(SetupScreen, {
			props: { initialPath: GAME_DIR, onready: (path: string) => ready.push(path) }
		});
		return ready;
	}

	it('is shown with reason and warnings although there is nothing to adopt', async () => {
		const user = userEvent.setup();
		const ready = mountWith([]);

		await user.click(screen.getByRole('button', { name: 'Continue' }));

		const reason = await screen.findByText(new RegExp(REASON));
		expect(reason.closest('li, p, section')?.textContent).toContain('DevCopy');
		expect(screen.getByText(new RegExp(WARNING))).toBeInTheDocument();
		expect(ready).toEqual([]);

		await user.click(screen.getByRole('button', { name: /continue/i }));

		await vi.waitFor(() => {
			expect(ready).toEqual([GAME_DIR]);
		});
		expect(rpc.payloads('init_game_dir')).toHaveLength(1);
		expect(rpc.payloads('adopt_mod')).toEqual([]);
	});

	it('is shown beside the mods that can be adopted, without offering it', async () => {
		const user = userEvent.setup();
		const ready = mountWith([TRADER]);

		await reachTheList(user);

		expect(screen.getAllByRole('checkbox')).toHaveLength(1);
		expect(screen.getByText(new RegExp(REASON))).toBeInTheDocument();
		expect(screen.getByText(new RegExp(WARNING))).toBeInTheDocument();
		await confirm(user);
		await vi.waitFor(() => {
			expect(ready).toEqual([GAME_DIR]);
		});
		expect(rpc.payloads('adopt_mod')).toEqual([{ path: GAME_DIR, target: TRADER }]);
	});

	it('lists entries that look alike each on its own', async () => {
		const user = userEvent.setup();
		const shown = 'SPT_Runtime/user/mods/Mod-\uFFFD';
		const ready: string[] = [];
		rpc.returns('init_game_dir', {
			game_dir: GAME_DIR,
			commit: '0123456789abcdef',
			spt_version: '4.1.0',
			warnings: [],
			pre_existing_mods: [],
			adopted: [],
			not_adopted: [
				{ path: shown, reason: 'The first name cannot be recorded.' },
				{ path: shown, reason: 'The second name cannot be recorded.' }
			]
		});
		render(SetupScreen, {
			props: { initialPath: GAME_DIR, onready: (path: string) => ready.push(path) }
		});

		await user.click(screen.getByRole('button', { name: 'Continue' }));

		expect(await screen.findByText(/The first name cannot be recorded\./)).toBeInTheDocument();
		expect(screen.getByText(/The second name cannot be recorded\./)).toBeInTheDocument();
		expect(screen.getAllByText(new RegExp(shown))).toHaveLength(2);
		await user.click(screen.getByRole('button', { name: /continue/i }));
		expect(ready).toEqual([GAME_DIR]);
	});
});
