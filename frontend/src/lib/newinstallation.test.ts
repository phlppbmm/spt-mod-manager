/**
 * Unit tests for creating a new SPT installation outside of any page.
 *
 * Setup: the transport is mocked, so each test decides when the creation ends,
 * which progress arrives and how a cancel request is answered. Assertions read
 * the published record and the calls that were sent. Reason: the creation takes
 * long and outlives the screen that started it, so this record alone decides
 * whether a second one may start and what a screen opened later shows.
 */

import { afterEach, describe, expect, it, vi } from 'vitest';

import type { InstallationVerdict, PlannedStep } from './api/client';
import { ApiError, type ProgressEvent } from './api/transport';
import {
	cancelCreation,
	dismissCreation,
	formatSize,
	getCreation,
	preferredGame,
	startCreation,
	stepStates,
	subscribeCreation,
	type Creation
} from './newinstallation';

const transport = vi.hoisted(() => ({ call: vi.fn(), subscribe: vi.fn() }));

vi.mock('./api/transport', async (importOriginal) => ({
	...(await importOriginal<typeof import('./api/transport')>()),
	call: transport.call,
	subscribe: transport.subscribe
}));

const CHOICE = { source: '/live', target: '/new', sptVersion: '5.0.0' };
const STEPS: PlannedStep[] = [
	{ name: 'check', title: 'Check your game', size: 0 },
	{ name: 'copy', title: 'Copy your game', size: 85_000_000_000 }
];
const RESULT = {
	game_dir: '/new',
	spt_version: '5.0.0',
	client_build: 48982,
	warnings: [],
	operation_id: 'op'
};

interface Answer {
	promise: Promise<unknown>;
	resolve: (value: unknown) => void;
	reject: (cause: unknown) => void;
}

/** An answer the test gives later. */
function answer(): Answer {
	let resolve: Answer['resolve'] = () => {};
	let reject: Answer['reject'] = () => {};
	const promise = new Promise<unknown>((accept, refuse) => {
		resolve = accept;
		reject = refuse;
	});
	return { promise, resolve, reject };
}

interface Backend {
	create: Answer;
	cancel: Answer;
	progress: (step: string, percent: number) => void;
	unsubscribe: ReturnType<typeof vi.fn>;
}

/** Answers the calls of one creation when the test says so. */
function backend(): Backend {
	const create = answer();
	const cancel = answer();
	let handler: (event: ProgressEvent) => void = () => {};
	const unsubscribe = vi.fn();
	transport.call.mockImplementation((name: string) =>
		name === 'create_new_installation' ? create.promise : cancel.promise
	);
	transport.subscribe.mockImplementation((_id: string, listener: typeof handler) => {
		handler = listener;
		return Promise.resolve(unsubscribe);
	});
	return {
		create,
		cancel,
		progress: (step, percent) =>
			handler({ operation_id: 'op', step, percent, message: `${step} ${percent}` }),
		unsubscribe
	};
}

afterEach(() => {
	dismissCreation();
	expect(getCreation()).toEqual({ phase: 'idle' });
	vi.resetAllMocks();
});

describe('startCreation', () => {
	it('publishes the run, its progress and its result', async () => {
		const server = backend();
		const seen: Creation['phase'][] = [];
		const stop = subscribeCreation((creation) => seen.push(creation.phase));

		const run = startCreation(CHOICE, STEPS);
		await vi.waitFor(() => expect(transport.call).toHaveBeenCalledOnce());
		server.progress('copy', 40);

		expect(getCreation()).toMatchObject({
			phase: 'running',
			choice: CHOICE,
			steps: STEPS,
			step: 'copy',
			progress: { percent: 40, message: 'copy 40' },
			cancelling: false
		});
		const [operationId] = transport.subscribe.mock.calls[0];
		expect(transport.call).toHaveBeenCalledWith('create_new_installation', {
			source: '/live',
			target: '/new',
			spt_version: '5.0.0',
			operation_id: operationId
		});

		server.create.resolve(RESULT);
		await run;
		stop();

		expect(getCreation()).toEqual({ phase: 'done', result: RESULT });
		expect(server.unsubscribe).toHaveBeenCalledOnce();
		expect(seen).toEqual(['idle', 'running', 'running', 'done']);
	});

	it('stays at the planned step while a report names one the plan does not have', async () => {
		const server = backend();
		const run = startCreation(CHOICE, STEPS);
		await vi.waitFor(() => expect(transport.call).toHaveBeenCalledOnce());
		server.progress('copy', 40);

		server.progress('something-else', 41);

		expect(getCreation()).toMatchObject({ step: 'copy', progress: { percent: 41 } });
		server.create.resolve(RESULT);
		await run;
	});

	it('refuses a second creation while one is going', async () => {
		const server = backend();
		const run = startCreation(CHOICE, STEPS);

		await startCreation({ ...CHOICE, target: '/other' }, STEPS);

		expect(getCreation()).toMatchObject({ phase: 'running', choice: CHOICE });
		server.create.resolve(RESULT);
		await run;
		expect(transport.call).toHaveBeenCalledOnce();
	});

	it.each([
		{
			id: 'the player cancelled',
			cause: new ApiError('Stopped.', 'INSTALLATION_CANCELLED'),
			expected: { cancelled: true, message: 'Stopped.', code: 'INSTALLATION_CANCELLED' }
		},
		{
			id: 'the backend failed',
			cause: new ApiError('The disk is full.', 'INSTALLATION_FAILED'),
			expected: { cancelled: false, message: 'The disk is full.', code: 'INSTALLATION_FAILED' }
		},
		{
			id: 'something else went wrong',
			cause: 'no answer',
			expected: { cancelled: false, message: 'no answer', code: '' }
		}
	])('keeps the choices when $id, and can start again with them', async ({ cause, expected }) => {
		const server = backend();
		const run = startCreation(CHOICE, STEPS);
		server.create.reject(cause);
		await run;

		expect(getCreation()).toEqual({
			phase: 'stopped',
			choice: CHOICE,
			steps: STEPS,
			...expected
		});

		backend().create.resolve(RESULT);
		await startCreation(CHOICE, STEPS);
		expect(getCreation()).toEqual({ phase: 'done', result: RESULT });
	});

	it('reports a progress channel that cannot be opened', async () => {
		transport.subscribe.mockRejectedValue(new Error('No connection.'));

		await startCreation(CHOICE, STEPS);

		expect(getCreation()).toMatchObject({ phase: 'stopped', message: 'No connection.' });
		expect(transport.call).not.toHaveBeenCalled();
	});
});

describe('cancelCreation', () => {
	it('asks once and waits for the run to end', async () => {
		const server = backend();
		const run = startCreation(CHOICE, STEPS);

		const cancel = cancelCreation();
		await cancelCreation();
		expect(getCreation()).toMatchObject({ cancelling: true });
		server.cancel.resolve({ message: 'Stopping after this file.' });
		await cancel;

		expect(getCreation()).toMatchObject({
			phase: 'running',
			cancelling: true,
			note: 'Stopping after this file.'
		});
		expect(
			transport.call.mock.calls.filter(([name]) => name === 'cancel_new_installation')
		).toEqual([['cancel_new_installation', { target: '/new' }]]);
		server.create.reject(new ApiError('Stopped.', 'INSTALLATION_CANCELLED'));
		await run;
		expect(getCreation()).toMatchObject({ phase: 'stopped', cancelled: true });
	});

	it('can be asked again after the request itself failed', async () => {
		const server = backend();
		const run = startCreation(CHOICE, STEPS);

		const cancel = cancelCreation();
		server.cancel.reject(new ApiError('Not reachable.', 'unreachable'));
		await cancel;

		expect(getCreation()).toMatchObject({
			phase: 'running',
			cancelling: false,
			note: 'Not reachable.'
		});
		server.create.resolve(RESULT);
		await run;
	});

	it('does not touch a run that ended before the answer came', async () => {
		const server = backend();
		const run = startCreation(CHOICE, STEPS);
		const cancel = cancelCreation();
		server.create.resolve(RESULT);
		await run;

		server.cancel.resolve({ message: 'Stopping.' });
		await cancel;

		expect(getCreation()).toEqual({ phase: 'done', result: RESULT });
	});

	it('does not touch the next run with an answer meant for the last one', async () => {
		const first = backend();
		const run = startCreation(CHOICE, STEPS);
		const cancel = cancelCreation();
		first.create.reject(new ApiError('Stopped.', 'INSTALLATION_CANCELLED'));
		await run;
		const second = backend();
		const next = startCreation(CHOICE, STEPS);

		first.cancel.resolve({ message: 'Stopping.' });
		await cancel;

		expect(getCreation()).toMatchObject({ phase: 'running', cancelling: false, note: '' });
		second.create.resolve(RESULT);
		await next;
	});

	it('does nothing when no creation is going', async () => {
		await cancelCreation();

		expect(transport.call).not.toHaveBeenCalled();
	});
});

describe('dismissCreation', () => {
	it('leaves a run that is going alone', async () => {
		const server = backend();
		const run = startCreation(CHOICE, STEPS);

		dismissCreation();

		expect(getCreation()).toMatchObject({ phase: 'running' });
		server.create.resolve(RESULT);
		await run;
	});
});

describe('stepStates', () => {
	it.each([
		{ id: 'nothing was reported yet', step: '', expected: ['waiting', 'waiting', 'waiting'] },
		{ id: 'the first step runs', step: 'a', expected: ['current', 'waiting', 'waiting'] },
		{ id: 'the last step runs', step: 'c', expected: ['done', 'done', 'current'] }
	])('is $expected when $id', ({ step, expected }) => {
		const steps = ['a', 'b', 'c'].map((name) => ({ name, title: name, size: 0 }));

		expect(stepStates(steps, step)).toEqual(expected);
	});
});

describe('formatSize', () => {
	it.each([
		{ bytes: 85_123_456_789, expected: '85.1 GB' },
		{ bytes: 999_960_000, expected: '1.0 GB' },
		{ bytes: 250_000_000, expected: '250 MB' },
		{ bytes: 1_200, expected: '1 MB' },
		{ bytes: 0, expected: '0 MB' }
	])('writes $bytes bytes as $expected', ({ bytes, expected }) => {
		expect(formatSize(bytes)).toBe(expected);
	});
});

describe('preferredGame', () => {
	const game = (
		path: string,
		verdict: InstallationVerdict | null
	): { path: string; verdict: InstallationVerdict | null } => ({ path, verdict });

	it.each([
		{ id: 'the one that fits', games: [game('/a', 'too_old'), game('/b', 'fits')], expected: '/b' },
		{
			id: 'one that can be turned back when none fits',
			games: [game('/a', 'too_old'), game('/b', 'newer')],
			expected: '/b'
		},
		{
			id: 'the first when none can be used',
			games: [game('/a', null), game('/b', 'too_old')],
			expected: '/a'
		},
		{ id: 'nothing without a game', games: [], expected: '' }
	])('is $id', ({ games, expected }) => {
		expect(preferredGame(games)).toBe(expected);
	});
});
