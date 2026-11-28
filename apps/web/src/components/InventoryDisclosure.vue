<script setup lang="ts">
import {computed} from 'vue';
import {number} from '../format';
const props=defineProps<{note:unknown;balance:unknown;product?:string}>();
const hasNote=computed(()=>typeof props.note==='string'&&props.note.trim().length>0);
</script>
<template><div v-if="hasNote" class="environment-source inventory-disclosure"><strong>{{product==='perpetual'?'合约持仓数量（BTC 口径）':'账户 BTC 资产余额'}}：{{number(balance,8)}} BTC</strong><details><summary>持仓口径说明</summary><p>{{product==='perpetual'?'合约数量不是 BTC 现货资产余额；启动建仓与成本按原生订单记录。':'原生交易仓位不等于账户资产总余额；初始资产不会被补造成开仓成交。'}}</p><p>{{note}}</p></details></div></template>
