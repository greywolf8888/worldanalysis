import unittest

from catalog_decisions import summary


def described(lines):
    return summary({'id': 'source', 'title': '内容教学', 'paragraphs': lines,
                    'coverage': 'complete'}, {}).summary


class SourceSummaryTests(unittest.TestCase):
    def test_audience_heading_uses_the_original_numbered_people(self):
        result = described(['适合学习人群', '1. 想打造个人IP的创业者。',
                            '2. 从事自媒体矩阵运营的人群。', '3. 想提升内容流量的创作者。',
                            '4. 从事短视频、图文运营的人员。',
                            '5. 想通过内容实现商业变现的人群。', '学习后的收获',
                            '1. 掌握AI时代内容分发的核心逻辑。'])
        self.assertEqual(result['conditions'], ['1. 想打造个人IP的创业者。',
                                                '2. 从事自媒体矩阵运营的人群。',
                                                '3. 想提升内容流量的创作者。'])

    def test_an_empty_audience_heading_is_not_a_condition(self):
        self.assertNotIn('conditions', described(['适合学习人群', '课程目录',
                                                  '1. 定位与选题.mp4']))

    def test_audience_list_stops_at_the_next_section_and_keeps_inline_requirements(self):
        result = described(['仅支持Windows 10', '适用对象：', '1. 内容运营者',
                            '课程目录', '1. 选题与剪辑.mp4', '需要自备耳机'])
        self.assertEqual(result['conditions'], ['仅支持Windows 10', '1. 内容运营者',
                                                '需要自备耳机'])

    def test_numbered_audience_heading_and_bullets_preserve_concrete_source_lines(self):
        result = described(['三、适合学习人群：', '- 零基础创作者', '• 自媒体运营人员',
                            '学习收获', '1. 掌握内容分发流程'])
        self.assertEqual(result['conditions'], ['- 零基础创作者', '• 自媒体运营人员'])

    def test_numbered_outline_heading_ends_the_audience_list(self):
        result = described(['一、适合人群：', '1. 自媒体创作者',
                            '二、课程目录', '1. 定位与剪辑.mp4'])
        self.assertEqual(result['conditions'], ['1. 自媒体创作者'])

    def test_numbered_learning_outcome_heading_ends_the_audience_list(self):
        result = described(['适合学习人群', '1. 内容运营人员',
                            '二、学习后的收获', '1. 掌握素材分发方法'])
        self.assertEqual(result['conditions'], ['1. 内容运营人员'])

    def test_chinese_numbered_audience_items_remain_supported(self):
        result = described(['适用人群：', '一、自媒体创作者', '二、内容运营人员',
                            '三、学习后的收获', '1. 掌握素材分发方法'])
        self.assertEqual(result['conditions'], ['一、自媒体创作者', '二、内容运营人员'])

    def test_section_boundaries_use_the_same_supported_list_prefixes(self):
        for prefix in ['2) ', '2）', '二）', '(2) ', '（二）', '• ', '- ']:
            for heading in ['课程目录', '学习后的收获']:
                with self.subTest(prefix=prefix, heading=heading):
                    result = described(['适合学习人群', '1. 自媒体创作者',
                                        prefix + heading, '1. 定位与剪辑.mp4'])
                    self.assertEqual(result['conditions'], ['1. 自媒体创作者'])

    def test_audience_headings_use_the_same_supported_list_prefixes(self):
        for prefix in ['2) ', '2）', '二）', '(2) ', '（二）', '• ', '- ']:
            with self.subTest(prefix=prefix):
                result = described([prefix + '适合学习人群：', '1. 自媒体创作者',
                                    '课程目录', '1. 定位与剪辑.mp4'])
                self.assertEqual(result['conditions'], ['1. 自媒体创作者'])

    def test_days_and_author_bio_do_not_replace_the_substantive_method(self):
        result = described(['Day1：定位与选题流程', '主讲介绍：', '文案系统创始人',
                            '课程目录', '第一天.mp4', '第二天.mp4', '文案模板.pdf'])
        self.assertEqual(result['methods'], ['Day1：定位与选题流程'])
        self.assertEqual(result['materials'], ['文案模板.pdf'])

    def test_sales_scripts_and_failure_cases_do_not_imply_supplied_files(self):
        result = described(['直播脚本优化', '失败案例拆解', '讲解智能体搭建及提示词模板',
                            '课程目录', '[1]–开营仪式.mp4', '[2]–第1课用AI做选题、剪辑.mp4'])
        self.assertEqual(result['methods'], ['[2]–第1课用AI做选题、剪辑'])
        self.assertEqual(result['materials'], ['讲解智能体搭建及提示词模板'])

    def test_claim_and_credentials_are_not_fallback_methods(self):
        result = described(['用AI搭建内容分发流程，流量获客翻10倍', '主讲介绍：',
                            '文案专家、成交文案系统创始人', '课程目录', '第一天.mp4'])
        self.assertEqual(result['methods'], ['用AI搭建内容分发流程'])


if __name__ == '__main__':
    unittest.main()
