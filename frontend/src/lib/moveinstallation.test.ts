/**
 * Unit tests for moving into a new installation outside of any page.
 *
 * Setup: the transport is mocked, so each test decides how every call of a move
 * is answered and which progress arrives. Assertions read the published record
 * and the calls that were sent. Reason: a move takes long, outlives the screen
 * that started it and can replace profiles, so this record alone decides what
 * is sent, to which folder, and what is left after a stop or an error.
 */

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import type { ApplyMoveResponse } from './api/client';
import type { ProgressEvent } from './api/transport';
import {
	continueMove,
	dismissMove,
	getMove,
	planFrom,
	refreshModList,
	startMove,
	stopMove,
	subscribeMove,
	type MoveJob
} from './moveinstallation';
import { beginRun, beginSync, changesMods, getOperations, onDataChanged } from './operations';

const transport = vi.hoisted(() => ({ call: vi.fn(), subscribe: vi.fn() }));

vi.mock('./api/transport', async (importOriginal) => ({
	...(await importOriginal<typeof import('./api/transport')>()),
	call: transport.call,
	subscribe: transport.subscribe
}));

const SETTINGS_STAY =
	'The new installation already has settings of the SPT launcher. They stay as they are.';
const JOB: MoveJob = {
	path: '/new',
	source: '/old',
	profiles: [
		{ id: 'aaa', name: 'Ann', replace: false },
		{ id: 'bbb', name: 'Bob', replace: true }
	],
	mods: [
		{ id: 1, name: 'Alpha', changedSettings: false },
		{ id: 2, name: 'Beta', changedSettings: true }
	]
};

interface Request {
	path: string;
	source: string;
	profiles: string[];
	replace_profiles: string[];
	mods: number[];
	share_prefix: boolean;
}

function result(overrides: Partial<ApplyMoveResponse> = {}): ApplyMoveResponse {
	return {
		profiles: [],
		profiles_kept: [],
		backups: [],
		mods: [],
		failed: [],
		messages: [],
		operation_id: 'op',
		...overrides
	};
}

/** What a backend without trouble answers. */
function moved({ profiles, mods }: Request): ApplyMoveResponse {
	return result({
		profiles,
		mods: mods.map((id) => ({ name: `Mod ${id}`, forge_id: id, version: '2.0.0' })),
		messages: mods.length === 0 ? ['A new prefix is used.'] : [SETTINGS_STAY, `Note on ${mods[0]}.`]
	});
}

function requests(): Request[] {
	return transport.call.mock.calls
		.filter(([name]) => name === 'apply_move')
		.map(([, payload]) => payload as Request);
}

let report: (event: ProgressEvent) => void = () => {};
const unsubscribe = vi.fn();

beforeEach(() => {
	transport.call.mockImplementation((_name: string, payload: Request) =>
		Promise.resolve(moved(payload))
	);
	transport.subscribe.mockImplementation((_id: string, handler: typeof report) => {
		report = handler;
		return Promise.resolve(unsubscribe);
	});
});

afterEach(() => {
	dismissMove();
	expect(getMove()).toEqual({ phase: 'idle' });
	expect(changesMods(getOperations())).toBe(false);
	vi.resetAllMocks();
});

describe('startMove', () => {
	it('moves all profiles in one call and then one mod per call', async () => {
		await startMove(JOB);

		expect(requests()).toMatchObject([
			{ path: '/new', source: '/old', profiles: ['aaa', 'bbb'], replace_profiles: ['bbb'], mods: [] },
			{ path: '/new', source: '/old', profiles: [], replace_profiles: [], mods: [1] },
			{ path: '/new', source: '/old', profiles: [], replace_profiles: [], mods: [2] }
		]);
		expect(requests().every((request) => !request.share_prefix)).toBe(true);
		expect(getMove()).toMatchObject({ phase: 'done', job: JOB });
		expect(unsubscribe).toHaveBeenCalledTimes(3);
	});

	it('gathers the results, without what later calls say about the settings just written', async () => {
		await startMove(JOB);

		expect(getMove()).toMatchObject({
			outcome: {
				profiles: ['aaa', 'bbb'],
				mods: [{ forge_id: 1 }, { forge_id: 2 }],
				messages: ['A new prefix is used.', 'Note on 1.', 'Note on 2.']
			}
		});
	});

	it('says that the settings stay when the first call found them there', async () => {
		transport.call.mockResolvedValue(result({ messages: [SETTINGS_STAY] }));

		await startMove(JOB);

		expect(getMove()).toMatchObject({ outcome: { messages: [SETTINGS_STAY] } });
	});

	it('goes on after a mod that could not be installed', async () => {
		const failure = { name: 'Alpha', forge_id: 1, reason: 'It needs Gamma.' };
		transport.call.mockImplementation((_name: string, payload: Request) =>
			Promise.resolve(payload.mods[0] === 1 ? result({ failed: [failure] }) : moved(payload))
		);

		await startMove(JOB);

		expect(getMove()).toMatchObject({
			phase: 'done',
			outcome: { failed: [failure], mods: [{ forge_id: 2 }] }
		});
	});

	it('publishes the step and its progress, and ignores progress that comes too late', async () => {
		let release: (value: unknown) => void = () => {};
		transport.call.mockImplementation((_name: string, payload: Request) =>
			payload.mods[0] === 1
				? new Promise((resolve) => (release = resolve))
				: Promise.resolve(moved(payload))
		);
		const phases: string[] = [];
		const stop = subscribeMove((move) => phases.push(move.phase));

		const run = startMove(JOB);
		await vi.waitFor(() => expect(requests()).toHaveLength(2));
		const event = { operation_id: 'op', step: 'mods', percent: 40, message: 'downloading' };
		report(event);
		expect(getMove()).toMatchObject({ phase: 'running', step: 1, progress: event });

		release(result());
		await run;
		report(event);

		expect(getMove().phase).toBe('done');
		expect(phases.at(0)).toBe('idle');
		stop();
	});

	it('does not start while mods are being changed elsewhere', async () => {
		const finish = beginRun();

		await startMove(JOB);

		expect(getMove()).toEqual({ phase: 'idle' });
		expect(transport.call).not.toHaveBeenCalled();
		finish?.();
	});

	it('is the only change while it runs, stays when dismissed, and reports itself once', async () => {
		const changed = vi.fn();
		const stop = onDataChanged(changed);

		const run = startMove(JOB);
		dismissMove();
		expect(getMove().phase).toBe('running');
		expect(beginRun()).toBeNull();
		await run;

		expect(changed).toHaveBeenCalledOnce();
		stop();
	});
});

describe('stopMove', () => {
	it('ends after the current mod and goes on with the rest', async () => {
		transport.call.mockImplementation((_name: string, payload: Request) => {
			if (payload.mods[0] === 1) {
				stopMove();
			}
			return Promise.resolve(moved(payload));
		});

		await startMove(JOB);
		expect(getMove()).toMatchObject({
			phase: 'stopped',
			step: 2,
			message: '',
			outcome: { mods: [{ forge_id: 1 }] }
		});

		await continueMove();
		expect(requests().map((request) => request.mods)).toEqual([[], [1], [2]]);
		expect(getMove()).toMatchObject({
			phase: 'done',
			outcome: { profiles: ['aaa', 'bbb'], mods: [{ forge_id: 1 }, { forge_id: 2 }] }
		});
	});

	it('does nothing when no move is going', async () => {
		stopMove();
		await continueMove();

		expect(getMove()).toEqual({ phase: 'idle' });
		expect(transport.call).not.toHaveBeenCalled();
	});
});

describe('an error of the call itself', () => {
	it('repeats the profiles with their replacements when continued', async () => {
		transport.call.mockRejectedValueOnce(new Error('The game is running.'));

		await startMove(JOB);
		expect(getMove()).toMatchObject({ phase: 'stopped', step: 0, message: 'The game is running.' });

		await continueMove();
		expect(requests()[1]).toMatchObject({ profiles: ['aaa', 'bbb'], replace_profiles: ['bbb'] });
		expect(getMove().phase).toBe('done');
	});

	it('repeats only the mod it happened to and keeps what is moved', async () => {
		let broken = true;
		transport.call.mockImplementation((_name: string, payload: Request) =>
			payload.mods[0] === 2 && broken
				? Promise.reject(new Error('The disk is full.'))
				: Promise.resolve(moved(payload))
		);

		await startMove(JOB);
		expect(getMove()).toMatchObject({
			phase: 'stopped',
			message: 'The disk is full.',
			outcome: { mods: [{ forge_id: 1 }] }
		});
		broken = false;
		await continueMove();

		expect(requests().map((request) => request.mods)).toEqual([[], [1], [2], [2]]);
		expect(requests().map((request) => request.replace_profiles)).toEqual([['bbb'], [], [], []]);
		expect(unsubscribe).toHaveBeenCalledTimes(4);
	});
});

describe('planFrom', () => {
	it('updates the mod list before it plans, and passes the progress on', async () => {
		const plan = { source: '/old' };
		transport.call.mockImplementation((name: string) => {
			if (name === 'plan_move') {
				report({ operation_id: 'op', step: 'check', percent: 10, message: 'Checking' });
				return Promise.resolve(plan);
			}
			return Promise.resolve({});
		});
		const progress = vi.fn();

		expect(await planFrom('/new', '/old', progress)).toEqual({ plan, listNote: '' });

		expect(transport.call.mock.calls.map(([name]) => name)).toEqual(['sync_catalog', 'plan_move']);
		expect(progress).toHaveBeenCalledWith(expect.objectContaining({ message: 'Checking' }));
		expect(unsubscribe).toHaveBeenCalledOnce();
	});

	it('plans with the old mod list and says so when it cannot be updated', async () => {
		transport.call.mockImplementation((name: string) =>
			name === 'sync_catalog' ? Promise.reject(new Error('No network.')) : Promise.resolve({})
		);

		const { listNote } = await planFrom('/new', '/old', () => {});

		expect(listNote).toMatch(/could not be updated.*No network\./);
		expect(getOperations().syncing).toBe(false);
	});
});

describe('refreshModList', () => {
	it('does not start a second update while one is going', async () => {
		const finish = beginSync();

		expect(await refreshModList('/new')).toMatch(/being updated right now/);

		expect(transport.call).not.toHaveBeenCalled();
		finish?.();
	});
});
