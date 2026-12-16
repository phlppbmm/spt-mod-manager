import { describe, expect, it } from 'vitest';
import type { Conflict } from './api/client';
import { warningMessages } from './warnings';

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
