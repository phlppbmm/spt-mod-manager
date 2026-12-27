/**
 * Component tests for moving from an older installation.
 *
 * Setup: `MoveInstallation` is mounted for the open folder `/new` with a
 * stubbed folder picker and canned answers for the plan, the move and the
 * waiting mods. Assertions read what the player sees and the payloads the real
 * `$lib/api/client` produced. Reason: the player decides here which profiles
 * are replaced, and has to learn from this screen alone what did not come along.
 */

import { render, screen, within } from '@testing-library/svelte';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { open } from '@tauri-apps/plugin-dialog';

import type { MoveMod, MoveProfile, PlanMoveResponse, WaitingMods } from '$lib/api/client';
import { dismissMove, getMove, stopMove } from '$lib/moveinstallation';
import { beginRun } from '$lib/operations';

import MoveInstallation from '$lib/components/MoveInstallation.svelte';
import { rpc } from '../support/rpc';

vi.mock('$lib/api/transport', async (importOriginal) => {
	const { transportMock } = await import('../support/rpc');
	return transportMock(await importOriginal<typeof import('$lib/api/transport')>());
});

vi.mock('@tauri-apps/plugin-dialog', () => ({ open: vi.fn(), save: vi.fn() }));

function profile(id: string, overrides: Partial<MoveProfile> = {}): MoveProfile {
	return {
		file: `${id}.json`,
		profile_id: id,
		nickname: id,
		level: 12,
		side: 'Bear',
		state: 'ready',
		reason: '',
		unproven: false,
		changed_since_move: false,
		...overrides
	};
}

function mod(name: string, id: number | null, overrides: Partial<MoveMod> = {}): MoveMod {
	return {
		names: [name],
		forge_id: id,
		version: '1.0.0',
		enabled: true,
		state: 'ready',
		new_version: '2.0.0',
		reason: '',
		candidates: [],
		settings: [],
		...overrides
	};
}

const PLAN: PlanMoveResponse = {
	source: '/old',
	source_version: '4.1.7',
	spt_version: '5.0.0',
	profiles: [
		profile('Ready'),
		profile('There', { state: 'there', reason: 'It has other content.' }),
		profile('Same', { state: 'same' }),
		profile('Broken', { state: 'unreadable', reason: 'It cannot be read.' })
	],
	mods: [
		mod('Alpha', 1, { settings: ['config/alpha.cfg'] }),
		mod('Sleeper', 2, { enabled: false }),
		mod('Present', 3, { state: 'installed' }),
		mod('Late', 4, { state: 'waiting', reason: 'There is no version yet.' }),
		mod('Stuck', 5, { state: 'blocked', reason: 'It needs Gamma.' }),
		mod('Homemade', null, { state: 'unlinked', reason: 'It is not linked.' })
	],
	notes: ['A profile cannot go back.'],
	checked: false,
	notice: 'The Forge cannot be reached.',
	operation_id: 'op'
};

const NOTHING_WAITS: WaitingMods = {
	source: null,
	source_version: '',
	mods: [],
	checked: true,
	notice: ''
};

interface MoveRequest {
	path: string;
	profiles: string[];
	replace_profiles: string[];
	mods: number[];
	operation_id: string;
}

function answer({ profiles, mods }: MoveRequest, overrides: Record<string, unknown> = {}): unknown {
	return {
		profiles,
		profiles_kept: [],
		backups: [],
		mods: mods.map((id) => ({ name: id === 1 ? 'Alpha' : 'Sleeper', forge_id: id, version: '2.0.0' })),
		failed: [],
		messages: [],
		operation_id: 'op',
		...overrides
	};
}

type User = ReturnType<typeof userEvent.setup>;

async function plan(user: User): Promise<void> {
	vi.mocked(open).mockResolvedValue('/old');
	await user.click(screen.getByRole('button', { name: /browse/i }));
	await user.click(screen.getByRole('button', { name: 'Check what can be moved' }));
	await screen.findByRole('button', { name: 'Start moving' });
}

function box(name: RegExp): HTMLElement {
	return screen.getByRole('checkbox', { name });
}

async function start(user: User): Promise<void> {
	await user.click(screen.getByRole('button', { name: 'Start moving' }));
}

function moves(): MoveRequest[] {
	return rpc.payloads('apply_move') as MoveRequest[];
}

beforeEach(() => {
	rpc.returns('sync_catalog', {});
	rpc.returns('plan_move', PLAN);
	rpc.returns('list_waiting_mods', NOTHING_WAITS);
	rpc.handle('apply_move', (payload) => answer(payload as MoveRequest));
});

afterEach(async () => {
	stopMove();
	await vi.waitFor(() => expect(getMove().phase).not.toBe('running'));
	dismissMove();
	rpc.reset();
	vi.mocked(open).mockReset();
});

describe('the plan', () => {
	it('shows versions, profiles, every kind of mod with its reason, and what to know first', async () => {
		const user = userEvent.setup();
		render(MoveInstallation, { props: { path: '/new' } });
		await plan(user);

		expect(rpc.payloads('plan_move')).toMatchObject([{ path: '/new', source: '/old' }]);
		expect(screen.getByText(/from SPT 4\.1\.7 to SPT 5\.0\.0/i)).toBeInTheDocument();
		expect(box(/^Ready/)).toBeChecked();
		expect(box(/^There.*replaces the profile.*backups folder/i)).not.toBeChecked();
		expect(box(/^Same.*already/)).toBeChecked();
		expect(box(/^Same/)).toBeDisabled();
		expect(screen.queryByRole('checkbox', { name: /^Broken/ })).not.toBeInTheDocument();
		expect(screen.getByText(/It cannot be read\./)).toBeInTheDocument();
		expect(box(/^Alpha.*1\.0\.0.*2\.0\.0/)).toBeChecked();
		expect(box(/^Sleeper.*switched off.*switched on/i)).not.toBeChecked();
		for (const [group, text] of [
			['Already there', 'Present'],
			['Not ported yet', 'There is no version yet.'],
			['Cannot be installed', 'It needs Gamma.'],
			['Not linked', 'Link it in the old installation first']
		]) {
			expect(within(screen.getByRole('group', { name: group })).getByText(new RegExp(text))).toBeInTheDocument();
		}
		expect(screen.getByText('A profile cannot go back.')).toBeInTheDocument();
		expect(screen.getByText('The Forge cannot be reached.')).toBeInTheDocument();
	});

	it('is still made when the mod list cannot be updated, and says so', async () => {
		const user = userEvent.setup();
		rpc.rejects('sync_catalog', new Error('No network.'));
		render(MoveInstallation, { props: { path: '/new' } });
		await plan(user);

		expect(screen.getByText(/could not be updated.*No network\./)).toBeInTheDocument();
	});

	it('says why there is none, and forgets an old one when the folder changes', async () => {
		const user = userEvent.setup();
		render(MoveInstallation, { props: { path: '/new' } });
		await plan(user);

		await user.type(screen.getByRole('textbox', { name: /old installation/i }), 'er');
		expect(screen.queryByRole('button', { name: 'Start moving' })).not.toBeInTheDocument();

		rpc.rejects('plan_move', new Error('It is not set up in sptmod yet.'));
		await user.click(screen.getByRole('button', { name: 'Check what can be moved' }));
		expect(await screen.findByRole('alert')).toHaveTextContent('It is not set up in sptmod yet.');
		expect(rpc.payloads('plan_move').at(-1)).toMatchObject({ source: '/older' });
	});

	it('cannot be started while mods are being changed elsewhere', async () => {
		const user = userEvent.setup();
		const finish = beginRun();
		render(MoveInstallation, { props: { path: '/new' } });
		await plan(user);

		expect(screen.getByRole('button', { name: 'Start moving' })).toBeDisabled();
		finish?.();
	});
});

describe('moving', () => {
	it('replaces a profile only when the player ticked it, and sends the ones already there along', async () => {
		const user = userEvent.setup();
		render(MoveInstallation, { props: { path: '/new' } });
		await plan(user);
		await user.click(box(/^There/));
		await user.click(box(/^Ready/));
		await user.click(box(/^Alpha/));
		await user.click(box(/^Sleeper/));
		await start(user);
		await screen.findByRole('button', { name: 'Close' });

		expect(moves()).toMatchObject([
			{ profiles: ['There', 'Same'], replace_profiles: ['There'], mods: [] },
			{ profiles: [], replace_profiles: [], mods: [2] }
		]);
	});

	it('shows which mod it is at, stops after it, and continues in the same folder', async () => {
		const user = userEvent.setup();
		let release: () => void = () => {};
		rpc.handle('apply_move', (payload) => {
			const request = payload as MoveRequest;
			return request.mods[0] === 1
				? new Promise((resolve) => (release = () => resolve(answer(request))))
				: answer(request);
		});
		const first = render(MoveInstallation, { props: { path: '/new' } });
		await plan(user);
		await user.click(box(/^Sleeper/));
		await start(user);
		await vi.waitFor(() => expect(moves()).toHaveLength(2));
		rpc.progress({
			operation_id: moves()[1].operation_id,
			step: 'mods',
			percent: 40,
			message: 'Alpha (1 of 1): downloading'
		});
		expect(await screen.findByText('Mod 1 of 2: Alpha')).toBeInTheDocument();
		expect(screen.getByText('40% — downloading')).toBeInTheDocument();

		first.unmount();
		render(MoveInstallation, { props: { path: '/other' } });
		expect(screen.getByText('/new')).toBeInTheDocument();
		await user.click(screen.getByRole('button', { name: 'Stop' }));
		expect(screen.getByRole('button', { name: /stopping/i })).toBeDisabled();
		release();

		await user.click(await screen.findByRole('button', { name: 'Continue' }));
		await screen.findByRole('button', { name: 'Close' });
		expect(moves().map(({ path, mods }) => [path, mods])).toEqual([
			['/new', []],
			['/new', [1]],
			['/new', [2]]
		]);
	});

	it('shows the message of an error and what was moved before it', async () => {
		const user = userEvent.setup();
		rpc.handle('apply_move', (payload) => {
			const request = payload as MoveRequest;
			if (request.mods.length > 0) {
				throw new Error('The game is running.');
			}
			return answer(request);
		});
		render(MoveInstallation, { props: { path: '/new' } });
		await plan(user);
		await start(user);

		expect(await screen.findByRole('alert')).toHaveTextContent('The game is running.');
		expect(screen.getByRole('button', { name: 'Continue' })).toBeInTheDocument();
		expect(screen.getByText('Ready', { exact: true })).toBeInTheDocument();
	});
});

describe('the result', () => {
	it('names what came along, what did not and why, and what is left to do', async () => {
		const user = userEvent.setup();
		rpc.handle('apply_move', (payload) => {
			const request = payload as MoveRequest;
			if (request.mods.length === 0) {
				return answer(request, {
					profiles: [],
					profiles_kept: ['Ready'],
					messages: ['A new prefix is used.']
				});
			}
			return request.mods[0] === 2
				? answer(request, {
						mods: [],
						failed: [{ name: 'Sleeper', forge_id: 2, reason: 'The download broke off.' }]
					})
				: answer(request);
		});
		render(MoveInstallation, { props: { path: '/new' } });
		await plan(user);
		await user.click(box(/^Sleeper/));
		await start(user);

		expect(await screen.findByText(/The download broke off\./)).toHaveTextContent('Sleeper');
		expect(screen.getByRole('group', { name: 'Left alone' })).toHaveTextContent('Ready');
		expect(screen.getByRole('group', { name: 'Mods' })).toHaveTextContent('Alpha 2.0.0');
		expect(screen.getByText('A new prefix is used.')).toBeInTheDocument();
		expect(screen.getByText(/settings of Alpha.*\/old/)).toBeInTheDocument();

		await user.click(screen.getByRole('button', { name: 'Close' }));
		expect(screen.getByRole('button', { name: 'Check what can be moved' })).toBeInTheDocument();
	});
});

describe('mods still waiting', () => {
	const WAITING: WaitingMods = {
		...NOTHING_WAITS,
		source: '/remembered',
		source_version: '4.1.7',
		mods: [mod('Late', 4, { state: 'waiting', reason: 'There is no version yet.' })]
	};

	it('shows nothing when nothing was ever moved here', async () => {
		render(MoveInstallation, { props: { path: '/new' } });
		await vi.waitFor(() => expect(rpc.payloads('list_waiting_mods')).toEqual([{ path: '/new' }]));

		expect(screen.queryByRole('button', { name: 'Look again' })).not.toBeInTheDocument();
	});

	it('looks again with a new mod list, and plans from the remembered folder', async () => {
		const user = userEvent.setup();
		rpc.returns('list_waiting_mods', WAITING);
		render(MoveInstallation, { props: { path: '/new' } });
		const list = await screen.findByRole('group', { name: 'Mods still waiting' });
		expect(within(list).getByRole('listitem')).toHaveTextContent(/Late.*There is no version yet\./);
		expect(screen.queryByRole('button', { name: /move what is ready/i })).not.toBeInTheDocument();

		rpc.returns('list_waiting_mods', { ...WAITING, mods: [mod('Late', 4)] });
		await user.click(screen.getByRole('button', { name: 'Look again' }));
		await user.click(await screen.findByRole('button', { name: /move what is ready/i }));

		await screen.findByRole('button', { name: 'Start moving' });
		expect(rpc.names()).toEqual([
			'list_waiting_mods',
			'sync_catalog',
			'list_waiting_mods',
			'sync_catalog',
			'plan_move'
		]);
		expect(rpc.payloads('plan_move')).toMatchObject([{ path: '/new', source: '/remembered' }]);
	});

	it('says when they cannot be read', async () => {
		rpc.rejects('list_waiting_mods', new Error('The record is damaged.'));
		render(MoveInstallation, { props: { path: '/new' } });

		expect(await screen.findByText('The record is damaged.')).toBeInTheDocument();
	});
});

describe('without an open folder', () => {
	it('asks for the setup first', () => {
		render(MoveInstallation, { props: { path: null } });

		expect(screen.getByText(/No game directory yet/)).toBeInTheDocument();
		expect(rpc.names()).toEqual([]);
	});
});
