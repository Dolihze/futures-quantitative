<template>
  <!-- 全局弹窗配置：所有 el-dialog 默认可拖动标题栏移动（单个弹窗需要禁用时写 :draggable="false"） -->
  <el-config-provider :dialog="{ draggable: true }">
    <!-- 深度行情页缓存：退出再进入时不销毁重建（echarts 实例、K 线数据、视图缩放、盘口缓存都保留），重进几乎瞬开。
         include 按组件名匹配（DepthMarket/index.vue 里用 defineOptions 声明了 name）；其它页面仍按需创建 / 销毁 -->
    <router-view v-slot="{ Component }">
      <KeepAlive :include="KEEP_ALIVE_PAGES">
        <component :is="Component" />
      </KeepAlive>
    </router-view>
  </el-config-provider>
</template>

<script setup>
// 根组件
const KEEP_ALIVE_PAGES = ['DepthMarket']
</script>
