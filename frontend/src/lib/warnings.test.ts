import { describe, expect, it } from 'vitest';
import type { Conflict } from './api/client';
import { keptMessages, notPutBackMessages, warningMessages } from './warnings';

function warning(message: string, mod: string = ''): Conflict {
	return { kind: 'tracked-file', severity: 'warning', message, path: null, mod };
}

describe('warningMessages', () => {
	it('collects the messages of all results in order and names each only once', () => {
		const results = [
			{ warnings: [warning('kept settings'), warning('shared file', 'Alpha')] },
			{ warnings: [] },
			{ warnings: [warning('shared file', 'Beta'), warning('replaced file')] }
		];

		expect(warningMessages(results)).toEqual(['kept settings', 'shared file', 'replaced file']);
	});

	it('has nothing to say without warnings', () => {
		expect(warningMessages([{ warnings: [] }])).toEqual([]);
	});
});

const SIX = ['a.json', 'b.json', 'c.json', 'd.json', 'e.json', 'f.json'];

describe('keptMessages', () => {
	it.each([
		{
			id: 'one file',
			files: ['a.json'],
			message: '1 file you or the game created in X is kept and comes back when Y: a.json'
		},
		{
			id: 'as many files as it names',
			files: SIX.slice(0, 5),
			message:
				'5 files you or the game created in X are kept and come back when Y: a.json, b.json, c.json, d.json, e.json'
		},
		{
			id: 'more files than it names',
			files: SIX,
			message:
				'6 files you or the game created in X are kept and come back when Y: a.json, b.json, c.json, d.json, e.json and 1 more'
		}
	])('says where the files are and what brings them back: $id', ({ files, message }) => {
		expect(keptMessages(files, 'in X', 'Y')).toEqual([message]);
	});

	it.each([{ files: [] }, { files: undefined }])('has nothing to say for $files', ({ files }) => {
		expect(keptMessages(files, 'in X', 'Y')).toEqual([]);
	});
});

describe('notPutBackMessages', () => {
	it.each([
		{
			id: 'one file',
			files: ['a.json'],
			message:
				'1 file you or the game created in X is still kept but was not put back, because its folder is not there any more: a.json'
		},
		{
			id: 'several files',
			files: ['a.json', 'b.json'],
			message:
				'2 files you or the game created in X are still kept but were not put back, because their folder is not there any more: a.json, b.json'
		}
	])('says why the files are missing: $id', ({ files, message }) => {
		expect(notPutBackMessages(files, 'in X')).toEqual([message]);
	});

	it.each([{ files: [] }, { files: undefined }])('has nothing to say for $files', ({ files }) => {
		expect(notPutBackMessages(files, 'in X')).toEqual([]);
	});
});
