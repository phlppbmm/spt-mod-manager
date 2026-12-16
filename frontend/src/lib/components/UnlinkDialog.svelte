<script lang="ts">
	import Dialog from './Dialog.svelte';
	import { unlinkMod } from '$lib/api/client';
	import { beginRun, reportChange } from '$lib/operations';

	interface Props {
		path: string;
		name: string;
		locked: boolean;
		/** The link is being removed from here. */
		busy: boolean;
		onclose: () => void;
	}

	let { path, name, locked, busy = $bindable(), onclose }: Props = $props();

	let error = $state('');

	async function unlink(): Promise<void> {
		const finish = beginRun();
		if (finish === null) {
			return;
		}
		const gameDir = path;
		busy = true;
		error = '';
		try {
			await unlinkMod(gameDir, name);
			onclose();
			reportChange(gameDir);
		} catch (cause) {
			error = cause instanceof Error ? cause.message : String(cause);
		} finally {
			busy = false;
			finish();
		}
	}
</script>

<Dialog
	title={`Remove the Forge link of ${name}?`}
	onclose={() => {
		if (!busy) {
			onclose();
		}
	}}
>
	<p>The mod stays as it is and gets no more updates.</p>
	{#if error !== ''}
		<p class="error-text">{error}</p>
	{/if}
	{#snippet actions()}
		<button type="button" class="btn-primary" disabled={locked} onclick={() => void unlink()}>
			{busy ? 'Removing…' : 'Remove link'}
		</button>
	{/snippet}
</Dialog>
