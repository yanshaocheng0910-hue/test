<script setup lang="ts">
import type {Preflight} from '../environment-types';
import {utc} from '../format';
import {sourceLimitationText} from '../source-display';
defineProps<{value:Preflight|null;loading:boolean;error:string}>();
const label={pass:'通过',warning:'提示',blocked:'阻断'};
</script>
<template><section class="environment-preflight" aria-label="环境预检" :aria-busy="loading"><div class="qw-section-heading"><h3>启动预检</h3><span v-if="value" class="status-label" :data-state="value.ready?'completed':'blocked'">{{value.ready?'当前检查通过':'尚不能启动'}}</span></div><p v-if="error" class="qw-alert" role="alert">{{error}} 未沿用旧预检。</p><p v-else-if="loading" class="data-status-note" role="status">正在核对当前环境配置、数据与授权…</p><template v-else-if="value"><p v-if="value.checked_at" class="qw-caption preflight-time">检查时间 {{utc(value.checked_at)}}</p><ul class="preflight-list"><li v-for="check in value.checks" :key="check.id"><div><strong>{{check.label}}</strong><span class="check-status" :data-check="check.status">{{label[check.status]}}</span></div><p>{{sourceLimitationText(check.detail)}}</p></li></ul><ul v-if="value.warnings?.length" class="environment-warnings"><li v-for="(warning,i) in value.warnings" :key="i">{{sourceLimitationText(warning)}}</li></ul></template><p v-else class="data-status-note">再次启动前，请点击“重新预检”。</p></section></template>
