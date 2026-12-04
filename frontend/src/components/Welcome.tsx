import { motion } from 'framer-motion'
import { useTranslation } from 'react-i18next'
import { MoleculeLogo } from './icons'
import { StaggerContainer, StaggerItem } from './animations/StaggerContainer'
import { fadeIn, logoEntrance } from '@/hooks/useAnimations'
import PageTitle from '@/components/ui/PageTitle'
import BodyText from '@/components/ui/BodyText'

/** Shown when the backend reports no library root. Configuring one is a
 *  config-file operation, so this screen states that instead of offering a form. */
export default function Welcome() {
  const { t } = useTranslation()

  return (
    <motion.div
      variants={fadeIn}
      initial="hidden"
      animate="visible"
      className="welcome-home"
    >
      <div className="welcome-home-inner">
        <StaggerContainer stagger={0.08}>
          <StaggerItem>
            <motion.div
              variants={logoEntrance}
              initial="hidden"
              animate="visible"
              className="welcome-logo"
            >
              <MoleculeLogo size={72} />
            </motion.div>
          </StaggerItem>

          <StaggerItem>
            <PageTitle className="welcome-title">MBForge</PageTitle>
          </StaggerItem>

          <StaggerItem>
            <BodyText size="lg" className="welcome-subtitle">
              {t('library.configureLibrary')}
            </BodyText>
          </StaggerItem>

          <StaggerItem>
            <BodyText className="welcome-description">
              {t('library.configureDescription')}
            </BodyText>
          </StaggerItem>
        </StaggerContainer>
      </div>
    </motion.div>
  )
}