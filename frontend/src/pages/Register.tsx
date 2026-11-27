import React from 'react'
import { useNavigate } from 'react-router-dom'
import RegisterModal from '../components/RegisterModal'

export const Register: React.FC = () => {
  const navigate = useNavigate()
  return <RegisterModal isOpen={true} onClose={() => navigate('/login')} />
}

export default Register
