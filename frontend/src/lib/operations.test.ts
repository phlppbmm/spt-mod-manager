/**
 * Unit tests for the record of the operations that are going.
 *
 * Setup: every test starts its operations through `begin` and ends them in
 * `afterEach`, because the record is shared by the tests of this file.
 * Assertions read what `begin` grants, the current record and what subscribers
 * are told. Reason: this record is what keeps two operations from changing the
 * same mods at once, also across pages.
 */

import { afterEach, describe, expect, it } from 'vitest';
import {
	beginRow,
	beginRun,
	beginSync,
	changesMods,
	getOperations,
	onDataChanged,
	reportChange,
	subscribeOperations
} from './operations';
import type { Operations } from './operations';
import { cached } from './viewcache';

const IDLE: Operations = { syncing: false, running: false, rows: [] };
const ROW = { gameDir: '/games/a', modId: 47 };

const ends: (() => void)[] = [];

/** Keeps the end function of a granted operation, and fails on a refused one. */
function granted(end: (() => void) | null): () => void {
	if (end === null) {
		throw new Error('the operation was refused');
	}
	ends.push(end);
	return end;
}

afterEach(() => {
	for (const end of ends.splice(0)) {
		end();
	}
	expect(getOperations()).toEqual(IDLE);
});

describe('beginSync', () => {
	it('refuses a second sync until the first one has ended', () => {
		const end = granted(beginSync());
		expect(beginSync()).toBeNull();
		expect(getOperations()).toEqual({ ...IDLE, syncing: true });

		end();

		granted(beginSync());
	});

	it.each([
		{ id: 'the sync starts first', begins: [beginSync, beginRun] },
		{ id: 'the run starts first', begins: [beginRun, beginSync] }
	])('goes on beside a run when $id', ({ begins }) => {
		for (const begin of begins) {
			granted(begin());
		}

		expect(getOperations()).toEqual({ ...IDLE, syncing: true, running: true });
	});
});

describe('beginRun', () => {
	it.each([
		{ id: 'another run', begin: beginRun },
		{ id: 'a row operation', begin: () => beginRow(ROW.gameDir, ROW.modId) }
	])('is refused beside $id until that one has ended', ({ begin }) => {
		const end = granted(begin());
		const before = getOperations();
		expect(beginRun()).toBeNull();
		expect(getOperations()).toEqual(before);

		end();

		granted(beginRun());
	});
});

describe('beginRow', () => {
	it.each([
		{ id: 'a run', begin: beginRun },
		{ id: 'an operation on the same mod', begin: () => beginRow(ROW.gameDir, ROW.modId) }
	])('is refused beside $id until that one has ended', ({ begin }) => {
		const end = granted(begin());
		const before = getOperations();
		expect(beginRow(ROW.gameDir, ROW.modId)).toBeNull();
		expect(getOperations()).toEqual(before);

		end();

		granted(beginRow(ROW.gameDir, ROW.modId));
	});

	it.each([
		{ id: 'another mod of the folder', other: { ...ROW, modId: 48 } },
		{ id: 'the same mod in another folder', other: { ...ROW, gameDir: '/games/b' } }
	])('is granted beside an operation on $id', ({ other }) => {
		granted(beginRow(other.gameDir, other.modId));
		granted(beginRow(ROW.gameDir, ROW.modId));

		expect(getOperations().rows).toEqual([other, ROW]);
	});
});

describe('ending an operation', () => {
	it('leaves a run going when the sync ends, and the sync when the run ends', () => {
		const endSync = granted(beginSync());
		granted(beginRun());
		endSync();
		expect(getOperations()).toEqual({ ...IDLE, running: true });

		granted(beginSync());
		ends[1]();
		expect(getOperations()).toEqual({ ...IDLE, syncing: true });
	});

	it('leaves the other row operations and the sync going', () => {
		granted(beginSync());
		const end = granted(beginRow(ROW.gameDir, ROW.modId));
		granted(beginRow(ROW.gameDir, 48));
		granted(beginRow('/games/b', ROW.modId));

		end();

		expect(getOperations()).toEqual({
			syncing: true,
			running: false,
			rows: [
				{ gameDir: ROW.gameDir, modId: 48 },
				{ gameDir: '/games/b', modId: ROW.modId }
			]
		});
	});
});

describe('changesMods', () => {
	it.each([
		{ id: 'nothing', value: IDLE, expected: false },
		{ id: 'a sync', value: { ...IDLE, syncing: true }, expected: false },
		{ id: 'a run', value: { ...IDLE, running: true }, expected: true },
		{ id: 'a row operation', value: { ...IDLE, rows: [ROW] }, expected: true }
	])('is $expected while $id is going', ({ value, expected }) => {
		expect(changesMods(value)).toBe(expected);
	});
});

describe('subscribeOperations', () => {
	it('tells the current value, then each change, and nothing once unsubscribed', () => {
		const endRun = granted(beginRun());
		const seen: Operations[] = [];
		const unsubscribe = subscribeOperations((value) => seen.push(value));

		expect(beginRun()).toBeNull();
		granted(beginSync());
		endRun();
		unsubscribe();
		granted(beginRow(ROW.gameDir, ROW.modId));

		expect(seen).toEqual([
			{ ...IDLE, running: true },
			{ ...IDLE, syncing: true, running: true },
			{ ...IDLE, syncing: true }
		]);
	});
});

describe('reportChange', () => {
	it('drops the cached views of the folder before it tells the listeners', async () => {
		const view = (gameDir: string) => cached(gameDir, 'list_mods', [], () => Promise.resolve(1));
		await Promise.all(['/games/a', '/games/b'].map((gameDir) => view(gameDir).refresh()));
		const seen: (number | undefined)[] = [];
		const unsubscribe = onDataChanged(() => seen.push(view('/games/a').value));

		reportChange('/games/a');
		unsubscribe();
		reportChange('/games/a');

		expect(seen).toEqual([undefined]);
		expect(view('/games/b').value).toBe(1);
	});
});
