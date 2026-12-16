import tailwind from '@tailwindcss/vite'
export default {stories:['../*.stories.jsx'],framework:'@storybook/react-vite',async viteFinal(config){config.plugins.push(tailwind());return config}}
