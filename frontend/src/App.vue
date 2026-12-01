<template>
  <!-- 全局弹窗配置：所有 el-dialog 默认可拖动标题栏移动（单个弹窗需要禁用时写 :draggable="false"） -->
  <el-config-provider :dialog="{ draggable: true }">
    <router-view />
  </el-config-provider>
</template>

<script setup>
// 根组件
</script>
